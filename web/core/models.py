from django.db import models
from django.utils import timezone




class Route(models.TextChoices):
    PENDING = "pending", "Pending"
    PROCESSED = "processed", "Processed"     # OCR read and saved (no decision rules applied)
    ACCEPTED = "accepted", "Accepted"
    REVIEW = "review", "Review"
    NO_PLATE = "no_plate", "No plate"
    DISCARDED = "discarded", "Discarded"     # no plate, or the best plate is below the manual limit
    FAILED = "failed", "Failed"


class Job(models.Model):
    class Status(models.TextChoices):
        RUNNING = "running"
        DONE = "done"
        ERROR = "error"

    input_path = models.CharField(max_length=500)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RUNNING)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    folder_count = models.PositiveIntegerField(default=0)
    error = models.TextField(blank=True)

    def __str__(self):
        return f"Job #{self.pk} ({self.status})"


class Folder(models.Model):
    # job is empty for folders processed by bots (bots work from the queue, not in "jobs")
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="folders", null=True, blank=True)
    path = models.CharField(max_length=500, db_index=True)   # indexed: looked up by path
    processed_by = models.CharField(max_length=100, blank=True)  # bot name, or "" for Prefect runs
    name = models.CharField(max_length=255, db_index=True)
    route = models.CharField(max_length=255, choices=Route.choices, default=Route.PENDING, db_index=True)
    scenario = models.CharField(max_length=255, blank=True, db_index=True)
    reason = models.TextField(blank=True)
    final_plate = models.CharField(max_length=20, blank=True, db_index=True)
    final_score = models.FloatField(null=True, blank=True)
    best_image = models.ForeignKey("Image", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    candidates = models.JSONField(default=dict, blank=True)
    # human review
    reviewed_plate = models.CharField(max_length=20, blank=True)
    reviewed_by = models.CharField(max_length=150, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class Image(models.Model):
    folder = models.ForeignKey(Folder, on_delete=models.CASCADE, related_name="images")
    path = models.CharField(max_length=500)
    file_name = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64, db_index=True)
    is_duplicate = models.BooleanField(default=False)
    is_corrupt = models.BooleanField(default=False)
    quality = models.FloatField(null=True, blank=True)
    quality_details = models.JSONField(default=dict, blank=True)
    plate_number = models.CharField(max_length=32, blank=True, db_index=True)
    plate_code = models.CharField(max_length=32, blank=True, db_index=True)
    plate_city = models.CharField(max_length=32, blank=True, db_index=True)
    confidence = models.FloatField(null=True, blank=True)
    final_score = models.FloatField(null=True, blank=True)
    api_response = models.JSONField(default=dict, blank=True)
    api_error = models.TextField(blank=True)
    # Timing (empty for images processed before timing was added):
    duration_ms = models.PositiveIntegerField(null=True, blank=True)       # rate-limit wait + read + OCR + retries
    api_attempts = models.PositiveSmallIntegerField(null=True, blank=True)  # OCR calls made (1 = first try)
    processed_at = models.DateTimeField(auto_now_add=True)

    @property
    def plate(self) -> str:
        """Code and number as one text, e.g. "R87728" ("" when no plate was read)."""
        return f"{self.plate_code}{self.plate_number}"

    def __str__(self):
        return self.file_name


# ============================================================================ bots
class Bot(models.Model):
    """One worker process of the assembly line. Every bot belongs to ONE stage
    (reader, preprocess, ocr, llm or trip) and only takes items from that stage's line.

    The supervisor reads this table: desired_running=True means "this bot should be
    running", and the bot itself reports its real state with a heartbeat.
    """

    class State(models.TextChoices):
        STOPPED = "stopped", "Stopped"
        STARTING = "starting", "Starting"
        RUNNING = "running", "Running"
        STOPPING = "stopping", "Stopping"
        CRASHED = "crashed", "Crashed"

    class Stage(models.TextChoices):
        READER = "reader", "Reading"
        PREPROCESS = "preprocess", "Preprocessing"
        OCR = "ocr", "OCR"
        LLM = "llm", "LLM"
        TRIP = "trip", "Trip"

    name = models.SlugField(max_length=50, unique=True)   # letters, numbers, - and _ only
    stage = models.CharField(max_length=12, choices=Stage.choices, default=Stage.OCR, db_index=True)
    shard = models.CharField(max_length=10, blank=True)   # reader bots only, e.g. "2/3"; set by the supervisor
    # The bot's own account for the outside service its stage calls (the OCR API for OCR bots).
    api_username = models.CharField(max_length=150, blank=True)
    api_password_encrypted = models.TextField(blank=True)  # never stored as plain text
    rate_limit = models.FloatField(default=0)              # API calls per second for this bot, 0 = no limit

    # What we WANT (set from React)
    desired_running = models.BooleanField(default=False)
    delete_requested = models.BooleanField(default=False)

    # What IS happening (reported by the bot / supervisor)
    state = models.CharField(max_length=10, choices=State.choices, default=State.STOPPED)
    pid = models.PositiveIntegerField(null=True, blank=True)
    host = models.CharField(max_length=255, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    last_heartbeat = models.DateTimeField(null=True, blank=True)
    current_task = models.TextField(blank=True)            # what it is doing right now
    processed = models.PositiveIntegerField(default=0)
    failed = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True)
    restarts = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    def set_password(self, raw: str) -> None:
        from .crypto import encrypt
        self.api_password_encrypted = encrypt(raw)

    def get_password(self) -> str:
        from .crypto import decrypt
        return decrypt(self.api_password_encrypted)

    def __str__(self):
        return self.name


class BotEvent(models.Model):
    """A short log line from a bot or the supervisor, shown on the Bots page."""
    bot = models.ForeignKey(Bot, on_delete=models.CASCADE, related_name="events")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    level = models.CharField(max_length=10, default="info")   # info / warning / error
    message = models.TextField()

    class Meta:
        ordering = ["-created_at"]


# ============================================================================ intake + assembly line
class IntakeFolder(models.Model):
    """One vehicle folder found by a reader bot.

    Its `stage` says where it is on the assembly line:
      reading       its images are still being preprocessed / read by OCR
      needs_llm     OCR read a plate, but below stages.ocr.trip_if_confidence_at_least: the LLM decides
      discard       no plate found, or the best plate is below stages.ocr.manual_if_confidence_at_least
      llm_running   an LLM bot is working on it
      needs_trip    the plate is decided; a trip must be created
      trip_running  a trip bot is working on it
      manual        a person must check it on the Review page
      wrong_direction   the camera file says the car drove the wrong way for this gate (see WrongDirection)
      done          trip created
      failed        it kept failing and was given up
    """

    class Stage(models.TextChoices):
        READING = "reading", "Images in progress"
        NEEDS_LLM = "needs_llm", "Waiting for LLM"
        LLM_RUNNING = "llm_running", "LLM working"
        NEEDS_TRIP = "needs_trip", "Waiting for trip"
        TRIP_RUNNING = "trip_running", "Trip being created"
        MANUAL = "manual", "Manual review"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"
        DISCARD = "discard", "Discarded"
        WRONG_DIRECTION = "wrong_direction", "Wrong direction"

    class Accuracy(models.TextChoices):
        LOW = "low", "Low accuracy"
        HIGH = "high", "High accuracy"

    path = models.CharField(max_length=500, unique=True)    # unique: registered once, even with many readers
    name = models.CharField(max_length=255, db_index=True)
    source = models.CharField(max_length=100, db_index=True)  # which configured source it came from
    accuracy = models.CharField(max_length=4, choices=Accuracy.choices)
    priority = models.PositiveSmallIntegerField(db_index=True)  # lower = first (low accuracy before high)
    stage = models.CharField(max_length=16, choices=Stage.choices, default=Stage.READING, db_index=True)
    # queue bookkeeping, used while an LLM or trip bot holds the folder
    taken_by = models.CharField(max_length=50, blank=True)
    taken_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.TextField(blank=True)
    failed_in = models.CharField(max_length=12, blank=True)       # stage it failed in (for "Retry")
    route_reason = models.CharField(max_length=255, blank=True)   # why it went to trip / llm / manual
    # where the OCR decision sent it: trip / llm / manual / discard / wrong_direction. Kept when the folder
    # moves on (an "llm" folder may be done by now), so "which folders went where" can still be listed.
    ocr_route = models.CharField(max_length=16, blank=True, db_index=True)
    # from the folder's .json file (correction.direction, correction.is_exit). direction stays empty when
    # the file has none: such a folder is never checked for its direction (its gate is still saved).
    direction = models.CharField(max_length=32, blank=True, db_index=True)   # e.g. "reverse", "forward"
    is_exit = models.BooleanField(null=True, blank=True)                     # True = exit gate, False = entry gate
    # where and when the pictures were taken, also from the .json file (pipeline/direction.py, read_site).
    # All text, all empty when the file does not say. Shown on every ticket.
    location = models.CharField(max_length=120, blank=True, db_index=True)   # the site, e.g. "Mazaya Center"
    location_id = models.CharField(max_length=32, blank=True)
    entrance = models.CharField(max_length=120, blank=True, db_index=True)   # the gate / area, e.g. "5655-Gate3 Entry1"
    access_point_id = models.CharField(max_length=32, blank=True)
    camera_ip = models.CharField(max_length=64, blank=True)
    event_time = models.CharField(max_length=32, blank=True)                 # as the camera wrote it, e.g. "2026-11-11 08:01:29"
    # the site camera's OWN plate read, from the same .json file (correction.anpr; pipeline/direction.py,
    # read_camera_plate). A second opinion next to our OCR. Saved and shown only; all empty when the file does not say.
    camera_plate_code = models.CharField(max_length=32, blank=True)          # anpr.category, e.g. "R"
    camera_plate_number = models.CharField(max_length=32, blank=True)        # anpr.text, e.g. "87728"
    camera_plate_city = models.CharField(max_length=32, blank=True)          # anpr.country, as one fixed name
    camera_confidence = models.CharField(max_length=8, blank=True)           # anpr.confidence, often empty
    camera_message = models.CharField(max_length=120, blank=True)            # anpr.message, e.g. "R_CCL_", "NP_"
    # the transaction, also from the .json file (pipeline/direction.py, read_transaction): what the verification
    # server needs to save a decision (VerificationLog). All text, empty when the file does not say.
    transaction_id = models.CharField(max_length=64, blank=True, db_index=True)   # correction.transactionid
    trigger_type = models.CharField(max_length=8, blank=True)                     # 0 = ANPR camera, else LPR
    anpr_focus_backward = models.CharField(max_length=8, blank=True)              # is_anpr_foucs_backward, "0"/"1"
    lpr_focus_backward = models.CharField(max_length=8, blank=True)               # is_lpr_focus_backward, "0"/"1"
    # OCR result of the folder: the highest-confidence plate any of its images gave
    plate_number = models.CharField(max_length=32, blank=True, db_index=True)
    plate_code = models.CharField(max_length=32, blank=True, db_index=True)
    plate_city = models.CharField(max_length=32, blank=True, db_index=True)
    confidence = models.FloatField(null=True, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)    # when its last image was through OCR
    image_count = models.PositiveIntegerField(default=0)
    sent_to = models.CharField(max_length=100, blank=True)        # Kafka topic it was last published to
    # LLM in Kafka mode: the request we wait for, and what the LLM answered (the OCR fields above stay)
    llm_request_id = models.CharField(max_length=40, blank=True)   # the newest request; older answers are ignored
    llm_plate_number = models.CharField(max_length=32, blank=True)
    llm_plate_code = models.CharField(max_length=32, blank=True)
    llm_plate_city = models.CharField(max_length=32, blank=True)
    llm_confidence = models.FloatField(null=True, blank=True)
    llm_asked_at = models.DateTimeField(null=True, blank=True)
    llm_answered_at = models.DateTimeField(null=True, blank=True)
    duplicate_count = models.PositiveIntegerField(default=0)
    total_bytes = models.BigIntegerField(default=0)
    folder_modified_at = models.DateTimeField(null=True)
    discovered_at = models.DateTimeField(auto_now_add=True, db_index=True)
    discovered_by = models.CharField(max_length=100, blank=True)   # which reader registered it
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        # "the next folders in this line": filter by stage, then priority, then oldest
        indexes = [models.Index(fields=["stage", "priority", "id"], name="folder_line_idx")]

    def __str__(self):
        return f"{self.name} ({self.accuracy}, {self.stage})"

    @property
    def plate(self) -> str:
        """Code and number as one text, e.g. "R87728" ("" when no plate was read)."""
        return f"{self.plate_code}{self.plate_number}"


class IntakeImage(models.Model):
    """One image inside an IntakeFolder, travelling through the image lines:

      new  ->  preprocessing  ->  cleaned  ->  ocr_running  ->  read
      (skipped: a duplicate of another image in the folder; failed: given up)
    """

    class Stage(models.TextChoices):
        NEW = "new", "Waiting for preprocessing"
        PREPROCESSING = "preprocessing", "Preprocessing"
        CLEANED = "cleaned", "Waiting for OCR"
        OCR_RUNNING = "ocr_running", "OCR working"
        READ = "read", "Read"
        SKIPPED = "skipped", "Skipped (duplicate)"
        FAILED = "failed", "Failed"

    folder = models.ForeignKey(IntakeFolder, on_delete=models.CASCADE, related_name="images")
    file_name = models.CharField(max_length=255)
    path = models.CharField(max_length=500)
    size_bytes = models.BigIntegerField()
    sha256 = models.CharField(max_length=64, db_index=True)   # fingerprint: same content = same hash
    is_duplicate = models.BooleanField(default=False)        # same content as another image in this folder
    modified_at = models.DateTimeField()
    # assembly line
    stage = models.CharField(max_length=14, choices=Stage.choices, default=Stage.NEW, db_index=True)
    priority = models.PositiveSmallIntegerField(default=0)   # copied from the folder: low accuracy first
    taken_by = models.CharField(max_length=50, blank=True)   # bot holding it right now
    taken_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.TextField(blank=True)
    failed_in = models.CharField(max_length=12, blank=True)       # stage it failed in (for "Retry")
    cleaned_path = models.CharField(max_length=500, blank=True)   # written by the preprocessing stage
    # written by the OCR stage
    plate_number = models.CharField(max_length=32, blank=True, db_index=True)
    plate_code = models.CharField(max_length=32, blank=True, db_index=True)
    plate_city = models.CharField(max_length=32, blank=True, db_index=True)
    confidence = models.FloatField(null=True, blank=True)
    api_response = models.JSONField(default=dict, blank=True)
    read_by = models.CharField(max_length=50, blank=True)              # the OCR bot that read it
    duration_ms = models.PositiveIntegerField(null=True, blank=True)   # rate-limit wait + OCR call + retries
    api_attempts = models.PositiveSmallIntegerField(null=True, blank=True)  # OCR calls made (1 = first try)

    class Meta:
        ordering = ["file_name"]
        indexes = [models.Index(fields=["stage", "priority", "id"], name="image_line_idx")]

    @property
    def plate(self) -> str:
        """Code and number as one text, e.g. "R87728" ("" when no plate was read)."""
        return f"{self.plate_code}{self.plate_number}"


class StageMinute(models.Model):
    """How many items each stage finished (or failed) per minute: the speed shown in the UI."""
    stage = models.CharField(max_length=12)
    minute = models.DateTimeField()
    done = models.PositiveIntegerField(default=0)
    failed = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["stage", "minute"], name="stage_minute_unique")]


class StageSettings(models.Model):
    """Settings of one assembly-line stage changed on the Pipeline page.

    config/settings.yaml ("stages:") holds the defaults; a value saved here wins.
    Bots read the merged settings before every batch, so a change applies within seconds,
    without restarting anything.
    """
    stage = models.CharField(max_length=12, unique=True)
    values = models.JSONField(default=dict, blank=True)     # e.g. {"batch_size": 50}
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.CharField(max_length=150, blank=True)

    def __str__(self):
        return f"{self.stage} settings"


class TuningRun(models.Model):
    """One test run on the Tuning page: "from now, measure this stage with the settings it has".
    The settings are written down at the start, the result is worked out from what the bots
    recorded between start and end (StageMinute, and OcrCall for OCR). Runs are compared to
    find the setting that gives the most good results a minute."""
    stage = models.CharField(max_length=12, db_index=True)
    name = models.CharField(max_length=80)
    started_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True, blank=True)      # planned end (a run of N minutes); empty = until stopped
    stopped_at = models.DateTimeField(null=True, blank=True)   # stopped by hand before the planned end
    started_by = models.CharField(max_length=150, blank=True)
    settings = models.JSONField(default=dict, blank=True)      # bots, items at the same time, limits... at the start

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.stage}: {self.name}"


class LlmCall(models.Model):
    """One request to the LLM service for one folder, and its answer when it came.
    Every request is kept, also unanswered and failed ones, like OcrCall for the OCR API."""
    folder = models.ForeignKey(IntakeFolder, on_delete=models.CASCADE, related_name="llm_calls")
    request_id = models.CharField(max_length=40, unique=True)       # "<folder id>-<request number>"
    attempt = models.PositiveSmallIntegerField(default=1)
    asked_at = models.DateTimeField(db_index=True)
    answered_at = models.DateTimeField(null=True, blank=True, db_index=True)   # empty = no answer (yet)
    bot = models.CharField(max_length=50, blank=True)               # the LLM bot that read the answer
    ok = models.BooleanField(default=False, db_index=True)
    plate_number = models.CharField(max_length=32, blank=True)
    plate_code = models.CharField(max_length=32, blank=True)
    plate_city = models.CharField(max_length=32, blank=True)
    confidence = models.FloatField(null=True, blank=True)
    model = models.CharField(max_length=80, blank=True)             # which model answered, as the service says
    duration_ms = models.PositiveIntegerField(null=True, blank=True)   # the service's own time for this request
    raw_response = models.JSONField(null=True, blank=True)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-asked_at"]

    def __str__(self):
        return f"{self.request_id} {'ok' if self.ok else 'no answer' if not self.answered_at else 'failed'}"


class ManualEntry(models.Model):
    """One visit of a folder to manual review. The row is created when the folder ARRIVES in manual,
    with what OCR and the LLM had read at that moment. The person's decision is filled in later:
    an empty action means nobody decided yet. A folder that comes to manual again gets a second row."""
    class Action(models.TextChoices):
        APPROVE = "approve", "Approved the plate shown"
        CORRECT = "correct", "Typed the correct plate"
        REJECT = "reject", "No readable plate"

    folder = models.ForeignKey(IntakeFolder, on_delete=models.CASCADE, related_name="manual_entries")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)   # when the folder arrived in manual
    came_from = models.CharField(max_length=255, blank=True)        # why it is in manual (the folder's route reason)
    # the person's decision: all empty until somebody decides
    action = models.CharField(max_length=8, choices=Action.choices, blank=True, db_index=True)
    plate_number = models.CharField(max_length=32, blank=True, db_index=True)   # stays empty for "reject"
    plate_code = models.CharField(max_length=32, blank=True)
    plate_city = models.CharField(max_length=32, blank=True)
    entered_by = models.CharField(max_length=150, blank=True)       # the login name of the person
    entered_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # what the machines had read, when the folder arrived in manual
    ocr_plate_number = models.CharField(max_length=32, blank=True)
    ocr_plate_code = models.CharField(max_length=32, blank=True)
    ocr_plate_city = models.CharField(max_length=32, blank=True)
    ocr_confidence = models.FloatField(null=True, blank=True)
    llm_plate_number = models.CharField(max_length=32, blank=True)
    llm_plate_code = models.CharField(max_length=32, blank=True)
    llm_plate_city = models.CharField(max_length=32, blank=True)
    llm_confidence = models.FloatField(null=True, blank=True)
    # Kafka: the row is saved first, then sent. Empty sent_at = not sent yet (the housekeeper sends it)
    sent_to = models.CharField(max_length=100, blank=True)          # the topic it was sent to
    sent_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [            # a folder waits for a person at most once at a time
            models.UniqueConstraint(fields=["folder"], condition=models.Q(action=""),
                                    name="one_open_manual_entry_per_folder")]

    def __str__(self):
        if not self.action:
            return f"{self.folder_id} waiting for a person"
        return f"{self.folder_id} {self.action} {self.plate_number or '-'} by {self.entered_by or '?'}"


class Trip(models.Model):
    """The trip data of one folder: the plate that was finally decided, where that plate came from,
    and whether the folder is low or high accuracy. The row is created when the folder ARRIVES at
    trip creation (stage needs_trip), then sent to the trip topic. One row per folder."""
    class Source(models.TextChoices):
        OCR = "ocr", "OCR was sure"
        LLM = "llm", "The LLM decided"
        MANUAL = "manual", "A person decided"

    folder = models.OneToOneField(IntakeFolder, on_delete=models.CASCADE, related_name="trip")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)   # when the folder arrived at trip creation
    accuracy = models.CharField(max_length=4, choices=IntakeFolder.Accuracy.choices, db_index=True)   # low / high
    # the plate the trip is created with
    plate_number = models.CharField(max_length=32, blank=True, db_index=True)
    plate_code = models.CharField(max_length=32, blank=True)
    plate_city = models.CharField(max_length=32, blank=True)
    confidence = models.FloatField(null=True, blank=True)           # of that plate; empty when a person decided
    plate_source = models.CharField(max_length=6, choices=Source.choices, db_index=True)
    came_from = models.CharField(max_length=255, blank=True)        # why it went to trip (the folder's route reason)
    # Kafka: the row is saved first, then sent. Empty sent_at = not sent yet (the housekeeper sends it)
    sent_to = models.CharField(max_length=100, blank=True)          # the topic it was sent to
    sent_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.folder_id} {self.plate_number or '-'} ({self.plate_source}, {self.accuracy} accuracy)"


class WrongDirection(models.Model):
    """A folder whose car drove the wrong way for its gate. Only folders whose .json file HAS a direction
    are checked: at an exit gate (is_exit 1) the direction must be reverse / moving away / rear, at an
    entry gate (is_exit 0) forward / approaching / front. Anything else gets a row here, and the folder
    stops at stage wrong_direction instead of going to trip, LLM or manual. One row per folder."""
    folder = models.OneToOneField(IntakeFolder, on_delete=models.CASCADE, related_name="wrong_direction")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)   # when the folder was stopped
    accuracy = models.CharField(max_length=4, choices=IntakeFolder.Accuracy.choices, db_index=True)   # low / high
    # what the camera file said, and what would have been right for this gate
    direction = models.CharField(max_length=32, db_index=True)      # as written in the file, e.g. "reverse"
    is_exit = models.BooleanField(db_index=True)                    # True = exit gate, False = entry gate
    expected = models.CharField(max_length=100, blank=True)         # e.g. "forward, approaching, front"
    # the plate OCR had read (empty when the folder was stopped before OCR, or no plate was found)
    plate_number = models.CharField(max_length=32, blank=True, db_index=True)
    plate_code = models.CharField(max_length=32, blank=True)
    plate_city = models.CharField(max_length=32, blank=True)
    confidence = models.FloatField(null=True, blank=True)
    came_from = models.CharField(max_length=255, blank=True)        # the reason text shown for the folder

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        gate = "exit" if self.is_exit else "entry"
        return f"{self.folder_id} {self.direction} at an {gate} gate ({self.plate_number or '-'})"


class OcrCall(models.Model):
    """One call to an OCR API for one image: what was asked, what came back, how long it took.
    Every call is kept, including failed ones and retries, so results can be checked later."""
    image = models.ForeignKey(IntakeImage, on_delete=models.CASCADE, related_name="ocr_calls")
    engine = models.CharField(max_length=50, default="default", db_index=True)
    bot = models.CharField(max_length=50, blank=True)
    called_at = models.DateTimeField(db_index=True)
    duration_ms = models.PositiveIntegerField(null=True, blank=True)
    status_code = models.PositiveSmallIntegerField(null=True, blank=True)        # empty = no answer at all
    ok = models.BooleanField(default=False, db_index=True)
    plate_number = models.CharField(max_length=32, blank=True, db_index=True)
    plate_code = models.CharField(max_length=32, blank=True, db_index=True)
    plate_city = models.CharField(max_length=32, blank=True, db_index=True)
    confidence = models.FloatField(null=True, blank=True)
    raw_response = models.JSONField(null=True, blank=True)    # the API's whole answer (long strings cut)
    error = models.TextField(blank=True)
    # new
    image_path = models.CharField(max_length=500, blank=True)         # the exact file sent (cleaned or original)
    url = models.CharField(max_length=300, blank=True)                 # which API endpoint was called

    class Meta:
        ordering = ["-called_at"]

    def __str__(self):
        plate = " ".join(p for p in (self.plate_code, self.plate_number) if p)
        return f"{self.engine} {self.status_code or 'no answer'} {plate or '-'}"


class TracedFunction(models.Model):
    """A function whose calls are logged in depth (inputs, result, time): see pipeline/tracing.py.
    A row = tracing is ON for that function; switched on the Logs page. Every bot re-reads
    this table every few seconds, so a switch applies without restarting anything."""
    name = models.CharField(max_length=200, unique=True)     # e.g. core.ocr_results._decide
    enabled_by = models.CharField(max_length=150, blank=True)
    enabled_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class VerificationLog(models.Model):
    """One decision for the verification server (192.168.1.18, `save-verification-log-bot`), in the same
    format as the C# Image Review Bot sends it (its CorrectionLog). Made by core/verification_log.py when a
    folder gets a bot decision; the row is saved first, sending comes later (phase 2: not built yet).

        action 1  verified by the bot      our trip (OCR sure, or the LLM sure)
        action 3  sent to an admin         discard (no plate), wrong direction
        action 5  sent to a user           manual review (OCR / LLM unsure, API failures)

    A trip a person decided on our Review page is not a bot decision: it gets no row.
    """

    class Status(models.TextChoices):
        DRY_RUN = "dry_run", "Dry run (never sent)"
        WAITING = "waiting", "Waiting to be sent"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    class Kind(models.TextChoices):
        TRIP = "trip", "Trip"
        MANUAL = "manual", "Manual review"
        DISCARD = "discard", "Discarded"
        WRONG_DIRECTION = "wrong_direction", "Wrong direction"

    folder = models.ForeignKey(IntakeFolder, on_delete=models.CASCADE, related_name="verification_logs")
    kind = models.CharField(max_length=16, choices=Kind.choices, db_index=True)
    # what the row was made for: one row per trip, per manual entry, or per discard / wrong-direction decision
    trip = models.OneToOneField(Trip, null=True, blank=True, on_delete=models.CASCADE, related_name="verification_log")
    manual_entry = models.OneToOneField(ManualEntry, null=True, blank=True, on_delete=models.CASCADE,
                                        related_name="verification_log")
    decided_at = models.DateTimeField(db_index=True)        # discard / wrong direction: the folder's read_at
    transaction_id = models.CharField(max_length=64, blank=True, db_index=True)
    action_type = models.PositiveSmallIntegerField(db_index=True)     # 1 / 3 / 5
    remarks = models.CharField(max_length=500, blank=True)           # UserRemarks
    record = models.JSONField(default=dict)                          # the whole body, exactly as it will be sent
    status = models.CharField(max_length=8, choices=Status.choices, db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    # sending (phase 2)
    attempts = models.PositiveSmallIntegerField(default=0)
    sent_at = models.DateTimeField(null=True, blank=True)
    status_code = models.PositiveSmallIntegerField(null=True, blank=True)
    answer = models.TextField(blank=True)                            # the server's answer, or the error

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["folder", "kind", "decided_at"], name="verification_once")]

    def __str__(self):
        return f"{self.folder.name} action {self.action_type} ({self.status})"
