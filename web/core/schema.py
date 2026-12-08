"""
API documentation: the request/response shapes and sample bodies shown in Swagger
(/api/docs/) and ReDoc (/api/redoc/).

WHY a separate file: most of our views are plain functions (@api_view), and the schema
generator can't guess what they read and return. Each view gets one decorator from here,
e.g. @docs.LOGIN, so the views themselves stay short and readable.
Nothing here changes how the API behaves; it only describes it.
"""
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (OpenApiExample, OpenApiParameter, OpenApiResponse, extend_schema,
                                   extend_schema_view, inline_serializer)
from rest_framework import serializers

from pipeline.stages import BOT_STAGES

from .serializers import BotEventSerializer, BotSerializer, FolderDetailSerializer, ReviewActionSerializer

STAGE_CHOICES = list(BOT_STAGES)          # reader, preprocess, ocr, llm, trip

ERROR = inline_serializer("Error", {"detail": serializers.CharField()})
STAGE_PATH = OpenApiParameter("stage", str, OpenApiParameter.PATH, enum=STAGE_CHOICES,
                              description="Stage of the assembly line")
NO_LOGIN = []                             # endpoints that work without a token


def _ex(name, value, summary=None, request=False, response=False, status=None):
    return OpenApiExample(name, value=value, summary=summary, request_only=request, response_only=response,
                          status_codes=[str(status)] if status else None)


# ============================================================================ Auth
LOGIN = extend_schema(
    tags=["Auth"], auth=NO_LOGIN, summary="Log in and get a token",
    description="Send the token back in every request as `Authorization: Token <token>`.",
    request=inline_serializer("LoginRequest", {"username": serializers.CharField(),
                                               "password": serializers.CharField()}),
    responses={200: inline_serializer("LoginResponse", {"token": serializers.CharField(),
                                                        "username": serializers.CharField()}),
               400: OpenApiResponse(ERROR, description="Wrong username or password")},
    examples=[_ex("Login", {"username": "operator", "password": "your-password"}, request=True),
              _ex("Token", {"token": "9944b09199c62bcf9418ad846dd0e4bbdfc6ee4b", "username": "operator"},
                  response=True, status=200),
              _ex("Wrong password", {"detail": "That username and password don't match."}, response=True, status=400)])

LOGOUT = extend_schema(tags=["Auth"], summary="Log out (the token stops working)", request=None,
                       responses={204: OpenApiResponse(description="Logged out")})

ME = extend_schema(
    tags=["Auth"], summary="Who am I",
    responses=inline_serializer("Me", {"username": serializers.CharField(),
                                       "review_count": serializers.IntegerField(help_text="folders waiting for review")}),
    examples=[_ex("Me", {"username": "operator", "review_count": 0}, response=True)])

# ============================================================================ Dashboard
ENVIRONMENT = extend_schema(
    tags=["Dashboard"], auth=NO_LOGIN, summary="Which environment and database (never a password)",
    responses=inline_serializer("Environment", {"env": serializers.ChoiceField(["local", "staging", "production"]),
                                                "read_only": serializers.BooleanField(),
                                                "database": serializers.CharField()}),
    examples=[_ex("Local", {"env": "local", "read_only": False, "database": "PostgreSQL localhost/anpr"}, response=True)])

STATS = extend_schema(
    tags=["Dashboard"], summary="Everything the Overview charts need",
    parameters=[OpenApiParameter("job", int, description="only this old pipeline run")],
    responses=OpenApiTypes.OBJECT,
    examples=[_ex("Stats", {
        "total": 143, "routes": {"processed": 140, "accepted": 0, "review": 0, "no_plate": 0, "failed": 3},
        "scenarios": [], "daily": [{"day": "2026-11-12", "processed": 140, "accepted": 0, "review": 0,
                                    "no_plate": 0, "failed": 3}],
        "score_bins": [{"bin": "0.85", "processed": 12, "accepted": 0, "review": 0, "no_plate": 0, "failed": 0}],
        "scatter": [{"confidence": 0.91, "quality": None, "route": "processed"}],
        "thresholds": {"accept_score": 0.85, "min_quality": 0.4}, "reviewed_today": 0, "jobs": []}, response=True)])

# ============================================================================ Folders
FOLDER_LIST = extend_schema(
    tags=["Folders"], summary="Folder results (Folders page), newest first",
    parameters=[OpenApiParameter("q", str, description="folder name or plate contains"),
                OpenApiParameter("route", str, description="comma-separated, e.g. processed,failed"),
                OpenApiParameter("scenario", str, description="comma-separated scenario codes"),
                OpenApiParameter("page", int)])

FOLDER_DETAIL = extend_schema(tags=["Folders"], summary="One folder with all its images")

REVIEW_NEXT = extend_schema(
    tags=["Folders"], summary="The oldest folder waiting for review",
    responses={200: FolderDetailSerializer, 204: OpenApiResponse(description="Nothing waiting for review")})

REVIEW = extend_schema(
    tags=["Folders"], summary="Approve, correct or reject a folder's plate",
    request=ReviewActionSerializer,
    responses={200: inline_serializer("ReviewResult", {"message": serializers.CharField(),
                                                       "folder": FolderDetailSerializer()}),
               400: OpenApiResponse(ERROR, description="e.g. the corrected plate has the wrong format")},
    examples=[_ex("Approve", {"action": "approve"}, request=True),
              _ex("Correct", {"action": "correct", "plate": "MH12AB1234"}, request=True),
              _ex("Reject", {"action": "reject"}, request=True)])

IMAGE_FILE = extend_schema(
    tags=["Folders"], summary="The image file itself",
    responses={(200, "image/*"): OpenApiTypes.BINARY, 404: OpenApiResponse(description="File not available")})

# ============================================================================ Bots
_BOT_REQ_EXAMPLES = [
    _ex("OCR bot with its API account", {"name": "ocr-gate1", "stage": "ocr", "api_username": "gate1-account",
                                         "password": "api-password", "rate_limit": 2}, request=True),
    _ex("Reader bot", {"name": "reader-1", "stage": "reader"}, request=True),
    _ex("Trip bot", {"name": "trip-1", "stage": "trip"}, request=True),
]
_BOT_RESPONSE = {
    "id": 7, "name": "ocr-gate1", "stage": "ocr", "shard": "", "api_username": "gate1-account", "has_account": True,
    "rate_limit": 2.0, "desired_running": True, "delete_requested": False, "state": "running", "pid": 104233,
    "host": "anpr-server", "started_at": "2026-11-13T09:12:04Z", "last_heartbeat": "2026-11-13T09:20:31Z",
    "heartbeat_age": 1, "healthy": True, "current_task": "Batch 12: 20 items", "processed": 240, "failed": 0,
    "last_error": "", "restarts": 0, "created_at": "2026-11-13T09:11:58Z"}

BOTS = extend_schema_view(
    list=extend_schema(tags=["Bots"], summary="All bots", parameters=[
        OpenApiParameter("stage", str, enum=STAGE_CHOICES, description="only bots of this stage"),
        OpenApiParameter("page_size", int, description="bots per page (default 50, max 1000)")]),
    create=extend_schema(tags=["Bots"], summary="Create a bot (switched off)", examples=_BOT_REQ_EXAMPLES + [
        _ex("Created", _BOT_RESPONSE | {"desired_running": False, "state": "stopped", "pid": None, "processed": 0},
            response=True, status=201)],
        description="OCR bots call the OCR API with their own account (`api_username` + `password`, stored "
                    "encrypted, never returned). The account is optional while the API is mocked."),
    retrieve=extend_schema(tags=["Bots"], summary="One bot", examples=[_ex("Bot", _BOT_RESPONSE, response=True)]),
    partial_update=extend_schema(tags=["Bots"], summary="Change a bot's API account or rate limit", examples=[
        _ex("New rate limit", {"rate_limit": 5}, request=True),
        _ex("New password", {"password": "new-api-password"}, request=True),
        _ex("Remove the account", {"api_username": ""}, request=True)],
        description="Applies from the bot's next batch. The stage can't change."),
    update=extend_schema(tags=["Bots"], summary="Replace a bot's editable fields"),
    destroy=extend_schema(tags=["Bots"], summary="Remove a bot", responses={
        204: OpenApiResponse(description="Removed at once (it wasn't running)"),
        202: OpenApiResponse(BotSerializer, description="Running: it finishes its batch, then the supervisor removes it")}),
    start=extend_schema(tags=["Bots"], summary="Switch a bot on", request=None, responses={
        200: BotSerializer, 409: OpenApiResponse(ERROR, description="It is being removed")}),
    stop=extend_schema(tags=["Bots"], summary="Switch a bot off (it finishes its batch first)", request=None,
                       responses=BotSerializer),
    events=extend_schema(tags=["Bots"], summary="A bot's last 50 events", responses=BotEventSerializer(many=True)),
)

# ============================================================================ Pipeline
_STAGE_EXAMPLE = {
    "stage": "ocr", "label": "OCR", "level": "image", "waiting": 157, "working": 20, "per_minute": 839.5,
    "failed": 0, "bots_wanted": 1, "bots_running": 1,
    "settings": {"trip_if_confidence_at_least": 0.85, "batch_size": 20, "parallel": 8, "max_attempts": 3,
                 "stuck_after_minutes": 10},
    "editable": {"batch_size": {"value": 20, "default": 20, "min": 1, "max": 1000, "decimal": False}},
    "can_switch_off": False, "enabled": True,
    "bots": ["… same shape as GET /api/bots/{id}/ …"]}

PIPELINE = extend_schema(
    tags=["Pipeline"], summary="Every stage: its line, speed, settings and bots",
    responses=OpenApiTypes.OBJECT,
    examples=[_ex("Overview", {
        "stages": [_STAGE_EXAMPLE], "images": {"cleaned": 157, "ocr_running": 20, "read": 560, "skipped": 14},
        "folders": {"reading": 36, "needs_llm": 91, "needs_trip": 16},
        "sources": [{"name": "data", "path": "./data", "accuracy": "high", "priority": 1}],
        "reader_mode": "scan", "kafka_topic": "anpr.folders",
        "use_prefect": False, "ocr_api_mock": True, "max_bots_per_stage": 50, "bots_managed_by": "supervisor"},
        response=True)])

PIPELINE_HISTORY = extend_schema(
    tags=["Pipeline"], summary="Finished and failed items per stage, minute by minute (Live flow page)",
    parameters=[OpenApiParameter("minutes", int, default=30, description="how far back, 5 to 240")],
    responses={200: OpenApiTypes.OBJECT, 400: ERROR},
    examples=[_ex("Last 3 minutes", {
        "minutes": ["2026-11-25T10:01:00Z", "2026-11-25T10:02:00Z", "2026-11-25T10:03:00Z"],
        "stages": {"ocr": {"done": [120, 0, 96], "failed": [0, 0, 2]}}}, response=True, status=200)])

PIPELINE_LIVE = extend_schema(
    tags=["Pipeline"], summary="Right now, in depth: oldest waits, what each bot holds, OCR calls, newest folders",
    responses=OpenApiTypes.OBJECT,
    examples=[_ex("Live", {
        "now": "2026-11-25T10:03:20Z",
        "stages": {"ocr": {"oldest_waiting_seconds": 95}},
        "holding": {"ocr-1": {"stage": "ocr", "count": 20, "oldest_seconds": 4, "items": ["cam_1.jpg", "cam_2.jpg"]}},
        "ocr": {"sample": 200, "avg_ms": 410, "slowest_ms": 2300, "retried": 3, "no_plate": 12, "avg_confidence": 0.94},
        "routed_last_minute": {"trip": 14, "llm": 3, "manual": 1, "discard": 2},
        "recent": [{"id": 7, "name": "ocr_4393072", "plate": "R87728", "city": "Dubai", "confidence": 1.0,
                    "stage": "needs_trip", "reason": "R87728 read with confidence 1.00", "images": 4,
                    "read_at": "2026-11-25T10:03:18Z", "seconds_to_read": 42}]}, response=True)])

PIPELINE_ROUTES = extend_schema(
    tags=["Pipeline"], summary="Which folders the OCR decision sent where: trip, LLM, manual review or discard",
    description="One route per call, newest first, 50 a page. `counts` has all four routes; `limits` are the "
                "plate-confidence limits the decision uses. A folder keeps its route when it moves on "
                "(`stage` is where it is now).",
    parameters=[OpenApiParameter("route", str, description="trip (default), llm, manual or discard"),
                OpenApiParameter("q", str, description="Part of a folder name or plate number"),
                OpenApiParameter("page", int, description="Page number, from 1")],
    responses={200: OpenApiTypes.OBJECT, 400: ERROR},
    examples=[_ex("Sent to the LLM", {
        "route": "llm", "counts": {"trip": 812, "llm": 96, "manual": 31, "discard": 12}, "count": 96, "page": 1,
        "pages": 2, "limits": {"trip": 0.95, "llm": 0.79, "manual": 0.4},
        "results": [{"id": 7, "result_id": 5, "name": "ocr_4393072", "plate": "R87728", "city": "Dubai",
                     "confidence": 0.82, "images": 4, "reason": "Best read R87728 has confidence 0.82, between 0.79 and 0.95",
                     "stage": "needs_trip", "stage_label": "Waiting for trip", "read_at": "2026-11-25T10:03:18Z"}]},
        response=True, status=200)])

_RUN = {"id": 3, "stage": "ocr", "label": "OCR", "unit": "images", "name": "2 bots × 2 at the same time",
        "started_at": "2026-11-30T09:00:00Z", "ended_at": "2026-11-30T09:10:00Z", "ends_at": "2026-11-30T09:10:00Z",
        "running": False, "started_by": "operator",
        "settings": {"bots_on": 2, "bots_running": 2, "parallel": 2, "batch_size": 20, "max_attempts": 3,
                     "mode": "kafka", "enabled": True, "rate_limits": [0, 0], "at_once": 4,
                     "calls_per_second_cap": None},
        "result": {"minutes": 10.0, "done": 451, "failed": 160, "failure_rate": 0.2619, "per_minute": 45.1,
                   "calls": 611, "p50_ms": 2186, "p95_ms": 4100, "at_once": 3.6,
                   "top_error": "HTTP 503: All servers failed"},
        "enough": True, "best": True}

TUNING = extend_schema(
    tags=["Pipeline"], summary="Tuning: bots, speed and verdict of every stage, and the test runs",
    description="`stages[].verdict` is one of off, idle, stopped, failing, bottleneck, behind, ok. The bottleneck is "
                "the stage whose line needs the longest time to empty. `runs` are the test runs, newest first. "
                "`best` is worked out from the finished runs, one entry per stage: `status` is untested, too_much, "
                "searching, capped or found; `best` is the smallest setting within 10% of the highest speed, `limit` "
                "the next bigger setting that did not help, `next` the setting to test next.",
    parameters=[OpenApiParameter("minutes", int, description="Period to look at, 10 to 10080 (default 60)")],
    responses={200: OpenApiTypes.OBJECT, 400: ERROR},
    examples=[_ex("One hour", {
        "now": "2026-11-30T09:15:00Z", "minutes": 60,
        "stages": [{"stage": "ocr", "label": "OCR", "unit": "images", "bots_on": 4, "bots_running": 4, "parallel": 8,
                    "batch_size": 20, "max_attempts": 3, "mode": "kafka", "enabled": True,
                    "rate_limits": [0.5, 1, 1.5, 0], "at_once": 32, "calls_per_second_cap": None,
                    "waiting": 33396, "working": 55, "failed_for_good": 32, "done": 2030, "failed": 3100,
                    "failure_rate": 0.6043, "failures_counted_in": "calls", "attempts": 5130, "minutes_worked": 60, "per_minute_now": 33.8, "per_minute_period": 33.8,
                    "minutes_to_empty": 988.0, "verdict": "failing"}],
        "series": {"bucket_minutes": 2, "stages": {"ocr": [{"t": "2026-11-30T08:16:00Z", "done": 70, "failed": 101}]}},
        "advice": [{"level": "bad", "stage": "ocr", "title": "OCR fails a lot",
                    "text": "60% of its work failed in this period."}],
        "best": [{"stage": "ocr", "label": "OCR", "unit": "images", "status": "found", "tested": 2,
                  "title": "Best: 2 bots × 2 at the same time",
                  "text": "It gives 45.1 images a minute. More does not help: 2 bots × 8 at the same time was 62% failed.",
                  "best": {"bots": 2, "parallel": 2, "cap": None, "at_once": 4, "runs": 1, "minutes": 10.0,
                           "per_minute": 45.1, "failure_rate": 0.1, "name": "2 bots × 2 at the same time"},
                  "limit": {"bots": 2, "parallel": 8, "cap": None, "at_once": 16, "runs": 1, "minutes": 10.0,
                            "per_minute": 20.0, "failure_rate": 0.62, "name": "2 bots × 8 at the same time",
                            "reason": "62% failed"},
                  "next": {"bots": 2, "parallel": 5, "name": "2 bots × 5 at the same time"},
                  "points": [], "limits": ["Kafka mode: the topic has 6 partitions, so more than 6 bots get no work."],
                  "from_history": False, "current_is_best": False, "minutes_to_empty": 740.5}],
        "runs": [_RUN], "run_minutes": [5, 10, 15, 30, 60]}, response=True, status=200)])

TUNING_START = extend_schema(
    tags=["Pipeline"], summary="Start a test run of one stage with the settings it has now",
    description="A run of the same stage that is still going is ended first. Without `minutes` it runs until stopped.",
    request=inline_serializer("TuningRunStart", {
        "stage": serializers.CharField(help_text="reader, preprocess, ocr, llm or trip"),
        "name": serializers.CharField(required=False, help_text="Empty = named after the settings"),
        "minutes": serializers.IntegerField(required=False, min_value=1, max_value=1440)}),
    responses={201: OpenApiTypes.OBJECT, 400: ERROR},
    examples=[_ex("Ten minutes of OCR", {"stage": "ocr", "name": "2 bots × 2", "minutes": 10}, request=True),
              _ex("Started", {"id": 3, "runs": [_RUN]}, response=True, status=201)])

TUNING_STOP = extend_schema(
    tags=["Pipeline"], summary="End a running test run now", request=None,
    responses={200: OpenApiTypes.OBJECT, 404: ERROR},
    examples=[_ex("Stopped", {"runs": [_RUN]}, response=True, status=200)])

TUNING_DELETE = extend_schema(
    tags=["Pipeline"], summary="Remove a test run from the list", request=None,
    responses={204: None, 404: ERROR})

OCR_REPORT = extend_schema(
    tags=["Pipeline"], summary="OCR API report: answer time, failures and their reasons, effect of load, tuning notes",
    description="Worked out from every stored call to the OCR API in the last `minutes`. `load` groups the calls by "
                "how many ran at the same moment: it shows from which load the API fails more or slows down.",
    parameters=[OpenApiParameter("minutes", int, description="Period to look at, 10 to 10080 (default 180)")],
    responses={200: OpenApiTypes.OBJECT, 400: ERROR},
    examples=[_ex("Three hours", {
        "now": "2026-11-26T10:15:00Z", "minutes": 180,
        "summary": {"calls": 6818, "ok": 3351, "failed": 3467, "failure_rate": 0.5085, "no_answer": 5, "no_plate": 310,
                    "p50_ms": 3080, "p95_ms": 5900, "max_ms": 35126, "failed_p50_ms": 6134, "active_minutes": 96,
                    "ok_per_minute": 34.9, "images_waiting": 36214, "images_in_work": 62, "images_read": 3351,
                    "images_failed": 0},
        "series": {"bucket_minutes": 5, "points": [{"t": "2026-11-26T08:00:00Z", "ok": 480, "failed": 96,
                                                    "failure_rate": 0.1667, "p50_ms": 1613, "p95_ms": 3900}]},
        "latency": [{"label": "1–2 s", "ok": 900, "failed": 12}],
        "errors": [{"reason": "HTTP 503: All servers failed", "count": 3462, "share": 0.9986}],
        "load": [{"label": "1–2", "low": 1, "high": 2, "calls": 400, "failed": 110, "failure_rate": 0.275,
                  "p50_ms": 2100, "good_per_minute": 31.0, "enough": True}],
        "bots": [{"name": "ocr-1", "running": True, "rate_limit": 0.5, "calls": 1203, "failed": 610,
                  "failure_rate": 0.5071, "p50_ms": 3200, "p95_ms": 6000, "good_per_minute": 6.2}],
        "settings": {"bots_running": 4, "parallel": 8, "batch_size": 20, "max_attempts": 3, "timeout_seconds": 30,
                     "retries": 3, "calls_at_once_possible": 32},
        "advice": [{"level": "bad", "title": "51% of the calls fail", "text": "Main reason: HTTP 503: All servers failed."}]},
        response=True, status=200)])

SCALE = extend_schema(
    tags=["Pipeline"], summary="Give a stage exactly N bots (the + / − buttons)",
    description="More: new bots `<stage>-<n>` are added, switched on. Fewer: the newest are removed, each finishing "
                "its batch first. Answers with the same body as GET /api/pipeline/.",
    parameters=[STAGE_PATH],
    request=inline_serializer("ScaleRequest", {"count": serializers.IntegerField(min_value=0)}),
    responses={200: OpenApiTypes.OBJECT, 400: ERROR, 404: OpenApiResponse(ERROR, description="Unknown stage"),
               403: OpenApiResponse(ERROR, description="Docker mode: scale the bot-<stage> service instead")},
    examples=[_ex("Two OCR bots", {"count": 2}, request=True)])

SETTINGS = extend_schema(
    tags=["Pipeline"], summary="Change a stage's settings (null = back to the settings.yaml default)",
    description="Editable: batch_size, parallel, max_attempts, stuck_after_minutes, pause_if_next_line_over, "
                "scan_every_seconds (reader), trip_if_confidence_at_least (ocr, 0–1). Bots use them from their "
                "next batch. `enabled` (true/false, preprocess only) switches preprocessing off: its waiting "
                "images move straight to the OCR line, and new images skip it.",
    parameters=[STAGE_PATH], request=OpenApiTypes.OBJECT,
    responses={200: inline_serializer("StageSettingsResult", {"stage": serializers.CharField(),
                                                              "settings": serializers.DictField()}),
               400: OpenApiResponse(OpenApiTypes.OBJECT, description="{setting: problem}")},
    examples=[_ex("Bigger batches", {"batch_size": 50, "parallel": 16}, request=True),
              _ex("Back to default", {"batch_size": None}, request=True),
              _ex("OCR: straight to trip from 0.9", {"trip_if_confidence_at_least": 0.9}, request=True),
              _ex("Switch preprocessing off", {"enabled": False}, request=True),
              _ex("Invalid", {"batch_size": "Use a number from 1 to 1000."}, response=True, status=400)])

_FAILED_ITEMS = inline_serializer("FailedItem", many=True, fields={
    "id": serializers.IntegerField(), "name": serializers.CharField(), "folder": serializers.CharField(),
    "failed_in": serializers.ChoiceField(STAGE_CHOICES), "error": serializers.CharField(),
    "attempts": serializers.IntegerField()})

FAILED = extend_schema(
    tags=["Pipeline"], summary="The newest failed items (max 200) with their error",
    parameters=[OpenApiParameter("level", str, enum=["image", "folder"], default="image")],
    responses=_FAILED_ITEMS,
    examples=[_ex("Failed image", [{"id": 812, "name": "cam_3.jpg", "folder": "ocr_4393072", "failed_in": "ocr",
                                    "error": "ConnectError: API unreachable", "attempts": 3}], response=True)])

RETRY = extend_schema(
    tags=["Pipeline"], summary="Send failed items back to the line they failed in",
    request=inline_serializer("RetryRequest", {
        "level": serializers.ChoiceField(["image", "folder"]),
        "ids": serializers.ListField(child=serializers.IntegerField(), required=False,
                                     help_text="only these; leave out for every failed item")}),
    responses={200: inline_serializer("RetryResult", {"moved": serializers.IntegerField(),
                                                      "folders_reopened": serializers.IntegerField()}),
               400: ERROR},
    examples=[_ex("Retry all failed images", {"level": "image"}, request=True),
              _ex("Retry two images", {"level": "image", "ids": [812, 813]}, request=True),
              _ex("Result", {"moved": 2, "folders_reopened": 1}, response=True, status=200)])


# ============================================================================ Logs
_LOG_FILE = inline_serializer("LogFile", {
    "name": serializers.CharField(), "size_bytes": serializers.IntegerField(),
    "current": serializers.BooleanField(help_text="false = an older part (name.log.1)"),
    "modified_at": serializers.DateTimeField()})
_LOG_ENTRY = inline_serializer("LogEntry", {
    "time": serializers.DateTimeField(), "level": serializers.CharField(), "logger": serializers.CharField(),
    "function": serializers.CharField(), "line": serializers.IntegerField(allow_null=True),
    "where": serializers.CharField(help_text="module.function, e.g. core.ocr_results._decide"),
    "trace": serializers.BooleanField(help_text="an in-depth line: a call, its result or its error"),
    "message": serializers.CharField(), "file": serializers.CharField()})

LOG_FILES = extend_schema(
    tags=["Logs"], summary="The log files (one per process)",
    description="The web app and every bot write their own file in the logs folder (ANPR_LOG_DIR).",
    responses={200: inline_serializer("LogFiles", {
        "saving": serializers.BooleanField(help_text="false: logs go to the console only"),
        "level": serializers.CharField(), "folder": serializers.CharField(),
        "files": serializers.ListField(child=_LOG_FILE)})})

LOG_LINES = extend_schema(
    tags=["Logs"], summary="Newest log lines, filtered",
    parameters=[
        OpenApiParameter("file", str, description="a file name from /api/logs/; empty or `all` = every current file, mixed by time"),
        OpenApiParameter("level", str, enum=["DEBUG", "INFO", "WARNING", "ERROR"], description="this level and worse"),
        OpenApiParameter("function", str, description="only this function, e.g. `core.ocr_results._decide`"),
        OpenApiParameter("trace", bool, description="only in-depth lines (calls, results, errors of traced functions)"),
        OpenApiParameter("q", str, description="words that must all be in the line, e.g. `decide folder=car_001`"),
        OpenApiParameter("limit", int, description="how many lines (default 300, at most 2000)")],
    responses={200: inline_serializer("LogLines", {
        "file": serializers.CharField(), "entries": serializers.ListField(child=_LOG_ENTRY),
        "matched": serializers.IntegerField(), "scanned": serializers.IntegerField(),
        "older_lines_not_read": serializers.BooleanField(help_text="only the end of a big file is read"),
        "functions": serializers.ListField(child=inline_serializer("LogFunctionCount", {
            "name": serializers.CharField(), "lines": serializers.IntegerField()}))}),
        400: OpenApiResponse(ERROR), 404: OpenApiResponse(ERROR, description="no such log file")})


_TRACEABLE = inline_serializer("TraceableFunctions", {
    "functions": serializers.ListField(child=inline_serializer("TraceableFunction", {
        "name": serializers.CharField(), "module": serializers.CharField(), "function": serializers.CharField(),
        "doc": serializers.CharField(), "traced": serializers.BooleanField(),
        "always_on": serializers.BooleanField(help_text="switched on by ANPR_TRACE in the env file")})),
    "applies_within_seconds": serializers.IntegerField()})

LOG_FUNCTIONS = extend_schema(
    tags=["Logs"], summary="Functions that can be traced in depth, and the switch",
    description="A traced function logs every call: its inputs, its result and how long it took. "
                "POST switches one function on or off; every bot follows within a few seconds.",
    request=inline_serializer("TraceSwitch", {"name": serializers.CharField(), "traced": serializers.BooleanField()}),
    responses={200: _TRACEABLE, 400: OpenApiResponse(ERROR)},
    examples=[_ex("Trace the routing decision", {"name": "core.ocr_results._decide", "traced": True}, request=True),
              _ex("Switch all off", {"name": "*", "traced": False}, request=True)])
