"""
The assembly-line queue, stored in PostgreSQL.

A "line" is simply every row with a given stage status. Bots only use the functions
below; when Redis or Kafka replaces PostgreSQL later, only THIS file changes.

    take()        a bot takes a batch from its line
    finish()      a finished item moves to its next line
    fail()        a failed item goes back to its line, or is given up after max attempts
    release()     a stopping bot hands back items it took but didn't start
    reclaim()     a restarted bot gives back what it held before it crashed
    return_stuck() items held too long by a silent bot go back to their line
    record()      count finished/failed items per minute (the speed shown in the UI)
    line_stats()  how many items wait / are being worked on, per stage
    retry()       failed items go back to the line of the stage they failed in
    settings_of() a stage's settings: settings.yaml defaults + changes saved on the Pipeline page
    set_enabled() switch a stage off (only preprocessing): its line is skipped
    first_image_stage() the line new images enter: "new", or "cleaned" when preprocessing is off
"""
import logging
from datetime import timedelta

from django.db import IntegrityError, connection, transaction
from django.db.models import Count, F, Q, Sum
from django.utils import timezone

from pipeline.stages import BOT_STAGES, IMAGE_FINISHED, STAGES
from pipeline.tracing import traced

from .models import Bot, IntakeFolder, IntakeImage, StageMinute, StageSettings

logger = logging.getLogger(__name__)

# Settings the Pipeline page may change, with their allowed range. Everything else in
# settings.yaml "stages:" can only be changed in the file.
EDITABLE_SETTINGS = {
    "batch_size": (1, 1000),
    "parallel": (1, 64),
    "max_attempts": (1, 20),
    "stuck_after_minutes": (1, 24 * 60),
    "pause_if_next_line_over": (0, 10_000_000),
    "scan_every_seconds": (5, 24 * 3600),
    "trip_if_confidence_at_least": (0.0, 1.0),     # decimals: the only settings that aren't whole numbers
    "llm_if_confidence_at_least": (0.0, 1.0),
    "manual_if_confidence_at_least": (0.0, 1.0),
}


# Stages that may be switched off on the Pipeline page. Images then skip them: with
# preprocessing off, the reader puts new images straight into the OCR line.
CAN_SWITCH_OFF = {"preprocess","llm"}
LLM_OFF_GOES_TO = "manual"      # LLM switched off: its folders go to a person instead
LLM_OFF_REASON = "LLM is switched off"


def settings_of(stage: str) -> dict:
    """settings.yaml defaults for this stage, with any value saved on the Pipeline page on top.
    Bots call this before every batch, so a change applies without a restart."""
    from pipeline.config import stage_defaults
    values = stage_defaults(stage)
    saved = StageSettings.objects.filter(stage=stage).values_list("values", flat=True).first()
    values.update(saved or {})
    return values


CONFIDENCE_LIMITS = ("trip_if_confidence_at_least", "llm_if_confidence_at_least", "manual_if_confidence_at_least")


def _limits_out_of_order(stage: str, changes: dict) -> dict:
    """The OCR confidence limits must go down: trip >= LLM >= manual. Returns {setting: problem}
    for a change that would break that order (checked against the values as they would be saved)."""
    if not any(key in changes for key in CONFIDENCE_LIMITS):
        return {}
    from pipeline.config import stage_defaults
    defaults = stage_defaults(stage)
    after = {**settings_of(stage), **{k: defaults.get(k) if v is None else v for k, v in changes.items()}}
    trip, llm, manual = (after.get(key) for key in CONFIDENCE_LIMITS)
    problems = {}
    if trip is not None and llm is not None and llm > trip:
        key = "llm_if_confidence_at_least" if "llm_if_confidence_at_least" in changes else "trip_if_confidence_at_least"
        problems[key] = f"The LLM limit ({llm}) can't be above the trip limit ({trip})."
    if llm is not None and manual is not None and manual > llm:
        key = "manual_if_confidence_at_least" if "manual_if_confidence_at_least" in changes else "llm_if_confidence_at_least"
        problems[key] = f"The manual limit ({manual}) can't be above the LLM limit ({llm})."
    return problems


def save_settings(stage: str, changes: dict, user: str = "") -> dict:
    """Validates and stores changes (None = back to the settings.yaml default). Returns the new
    settings. "enabled": true/false switches a stage on or off (only those in CAN_SWITCH_OFF)."""
    changes = dict(changes)
    enabled = changes.pop("enabled", None)
    errors = {}
    if enabled is not None and stage not in CAN_SWITCH_OFF:
        errors["enabled"] = "This stage can't be switched off."
    elif enabled is not None and not isinstance(enabled, bool):
        errors["enabled"] = "Use true or false."
    for key, value in changes.items():
        if key not in EDITABLE_SETTINGS:
            errors[key] = "This setting can't be changed here."
            continue
        if value is None:
            continue
        low, high = EDITABLE_SETTINGS[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            errors[key] = f"Use a number from {low} to {high}."
    if not errors:
        errors = _limits_out_of_order(stage, changes)
    if errors:
        raise ValueError(errors)
    if changes:
        row, _ = StageSettings.objects.get_or_create(stage=stage)
        for key, value in changes.items():
            if value is None:
                row.values.pop(key, None)
            else:
                low, _ = EDITABLE_SETTINGS[key]
                row.values[key] = float(value) if isinstance(low, float) else int(value)
        row.updated_by = user
        row.save()
    if enabled is not None:
        set_enabled(stage, enabled, user)
    now = settings_of(stage)
    logger.info("settings changed stage=%s by=%s changes=%s enabled=%s -> now=%s", stage, user or "-", changes,
                enabled, now)
    return now


def is_enabled(stage: str) -> bool:
    return bool(settings_of(stage).get("enabled", True))


def set_enabled(stage: str, on: bool, user: str = "") -> int:
    """Switches a stage on or off. Switching off moves the items waiting in its line on to
    the next line at once (preprocessing off: "new" images go straight to OCR). Items a bot
    is working on right now finish normally. Returns how many items were moved."""
    if stage not in CAN_SWITCH_OFF:
        raise ValueError(f"The {stage} stage can't be switched off.")
    row, _ = StageSettings.objects.get_or_create(stage=stage)
    row.values["enabled"] = bool(on)
    row.updated_by = user
    row.save()
    return 0 if on else skip_switched_off()


def skip_switched_off() -> int:
    """Moves items waiting in the line of a switched-off stage on to the next line. Called
    when a stage is switched off, and by the housekeeping round (an item can still land in
    the old line at the very moment of switching)."""
    moved = 0
    for name in CAN_SWITCH_OFF:
        if is_enabled(name):
            continue
        waiting = model_of(name).objects.filter(stage=STAGES[name].waits_in)
        if name == "llm":               # folders: they are finished for the bots, a person decides
            moved += waiting.update(stage=LLM_OFF_GOES_TO, route_reason=LLM_OFF_REASON,
                                    finished_at=timezone.now())
        else:                           # preprocessing: images go straight to the OCR line
            moved += waiting.update(stage=STAGES[name].goes_to)
    if moved:
        _send_ready_to_ocr()
    return moved


def _send_ready_to_ocr() -> None:
    """Images just skipped preprocessing: with OCR on Kafka, their folders are ready now."""
    from pipeline.config import stage_mode
    if stage_mode("ocr") == "kafka":
        from .kafka_bridge import publish_ready_safely     # only needs Kafka when OCR uses it
        publish_ready_safely()


def first_image_stage() -> str:
    """The line a newly registered image enters: preprocessing's, or OCR's when it's off."""
    pre = STAGES["preprocess"]
    return pre.waits_in if is_enabled("preprocess") else pre.goes_to

def first_line_length(up_to: int) -> int:
    """How many images wait in the first line. Stops counting at up_to + 1."""
    line = first_image_stage()
    waiting = IntakeImage.objects.filter(stage=line)
    return waiting[:up_to + 1].count()



def model_of(stage: str):
    return IntakeImage if STAGES[stage].level == "image" else IntakeFolder


# ---------------------------------------------------------------- taking work
@traced
def take(stage: str, bot: str, size: int) -> list:
    """Gives this bot up to `size` waiting items, lowest priority number (low accuracy) first.

    WHY IT'S SAFE WITH MANY BOTS: on PostgreSQL the rows are picked with
    FOR UPDATE SKIP LOCKED: rows another bot is taking at this very moment are locked,
    so this bot skips them and takes the next ones. No bot waits, none gets a duplicate.
    (SQLite has no SKIP LOCKED, but our SQLite settings run one writer at a time,
    which is also safe, just slower.)
    """
    s = STAGES[stage]
    Model = model_of(stage)
    with transaction.atomic():
        line = Model.objects.filter(stage=s.waits_in).order_by("priority", "id")
        if connection.features.has_select_for_update_skip_locked:
            line = line.select_for_update(skip_locked=True)
        ids = list(line.values_list("id", flat=True)[:size])
        if not ids:
            return []
        Model.objects.filter(id__in=ids, stage=s.waits_in).update(
            stage=s.working, taken_by=bot, taken_at=timezone.now(), attempts=F("attempts") + 1)
    logger.debug("take stage=%s bot=%s asked=%d took=%d ids=%s", stage, bot, size, len(ids), ids)
    return list(Model.objects.filter(id__in=ids, stage=s.working, taken_by=bot).order_by("priority", "id"))


def take_folder_images(stage: str, bot: str, folder_id: int, stuck_after_minutes: float) -> list:
    """Kafka mode: the bot got a message for ONE folder. Takes that folder's images that still
    need this stage: waiting ones, ones this bot held before, and ones held by a DEAD bot (it
    has no recent heartbeat, or has held them longer than stuck_after_minutes). Images already
    finished, or being worked on by a live bot, are left alone."""
    from pipeline.config import load_config
    s = STAGES[stage]
    now = timezone.now()
    held = IntakeImage.objects.filter(folder_id=folder_id, stage=s.working).exclude(taken_by=bot)
    holders = set(held.values_list("taken_by", flat=True))
    alive_since = now - timedelta(seconds=load_config()["bots"]["stale_after_seconds"])
    alive = set(Bot.objects.filter(name__in=holders, last_heartbeat__gte=alive_since).values_list("name", flat=True))
    takeable = (Q(stage=s.waits_in) | Q(stage=s.working, taken_by=bot)
                | Q(stage=s.working, taken_by__in=holders - alive)
                | Q(stage=s.working, taken_at__lt=now - timedelta(minutes=stuck_after_minutes)))
    with transaction.atomic():
        line = IntakeImage.objects.filter(takeable, folder_id=folder_id)
        if connection.features.has_select_for_update_skip_locked:
            line = line.select_for_update(skip_locked=True)
        ids = list(line.values_list("id", flat=True))
        if not ids:
            return []
        IntakeImage.objects.filter(takeable, id__in=ids).update(
            stage=s.working, taken_by=bot, taken_at=now, attempts=F("attempts") + 1)
    return list(IntakeImage.objects.filter(id__in=ids, stage=s.working, taken_by=bot).order_by("id"))


def folder_images_held(stage: str, folder_id: int) -> bool:
    """Kafka mode: is a bot working on images of this folder in this stage right now?"""
    return IntakeImage.objects.filter(folder_id=folder_id, stage=STAGES[stage].working).exists()


# ---------------------------------------------------------------- results
@traced
def finish(stage: str, item, bot: str, to: str, **fields) -> bool:
    """Moves a finished item to the line `to`. Returns False if the bot no longer held it
    (it was returned as stuck and maybe taken by another bot), so nothing is overwritten."""
    s = STAGES[stage]
    extra = {"finished_at": timezone.now()} if s.level == "folder" and to in ("done", "manual") else {}
    # attempts restarts at 0: each stage gives an item its own max_attempts tries
    moved = bool(model_of(stage).objects.filter(id=item.id, stage=s.working, taken_by=bot).update(
        stage=to, taken_by="", taken_at=None, last_error="", attempts=0, **extra, **fields))
    if moved:
        logger.debug("finish stage=%s id=%s bot=%s -> %s", stage, item.id, bot, to)
    else:
        logger.warning("finish stage=%s id=%s bot=%s: no longer held by this bot, result NOT saved", stage, item.id, bot)
    return moved


@traced
def fail(stage: str, item, bot: str, error: str, max_attempts: int) -> str:
    """Back to the line for another try, or 'failed' once it has had max_attempts."""
    s = STAGES[stage]
    Model = model_of(stage)
    attempts = Model.objects.filter(id=item.id).values_list("attempts", flat=True).first() or 0
    to = "failed" if attempts >= max_attempts else s.waits_in
    Model.objects.filter(id=item.id, stage=s.working, taken_by=bot).update(
        stage=to, taken_by="", taken_at=None, last_error=error[:2000], failed_in=stage if to == "failed" else "")
    logger.warning("fail stage=%s id=%s bot=%s attempts=%d/%d -> %s error=%s", stage, item.id, bot, attempts,
                   max_attempts, "FAILED (given up)" if to == "failed" else f"back to {to}", error[:300])
    return to


def release(stage: str, items, bot: str) -> int:
    """A stopping bot gives back items it took but never processed (the try isn't counted)."""
    s = STAGES[stage]
    return model_of(stage).objects.filter(id__in=[i.id for i in items], stage=s.working, taken_by=bot).update(
        stage=s.waits_in, taken_by="", taken_at=None, attempts=F("attempts") - 1)


@traced
def reclaim(stage: str, bot: str, max_attempts: int) -> int:
    """A bot that (re)starts gives back the items still held under its name: they come from
    its previous run, which crashed or was killed. Like return_stuck, but at once. An item
    that has used all its attempts (it may be what crashed the bot) is failed instead."""
    s = STAGES[stage]
    held = model_of(stage).objects.filter(stage=s.working, taken_by=bot)
    failed = held.filter(attempts__gte=max_attempts).update(
        stage="failed", taken_by="", taken_at=None, failed_in=stage,
        last_error="Its bot stopped while working on it, on every attempt")
    back = held.filter(attempts__lt=max_attempts).update(stage=s.waits_in, taken_by="", taken_at=None)
    if failed or back:
        logger.warning("reclaim stage=%s bot=%s back_to_line=%d failed=%d (max_attempts=%d)", stage, bot, back, failed,
                       max_attempts)
    return failed + back


@traced
def return_stuck(stage: str, minutes: float, max_attempts: int) -> int:
    """Items held longer than `minutes` (their bot died or hangs) go back to the line,
    or are failed if they've already used all their attempts."""
    s = STAGES[stage]
    Model = model_of(stage)
    stuck = Model.objects.filter(stage=s.working, taken_at__lt=timezone.now() - timedelta(minutes=minutes))
    failed = stuck.filter(attempts__gte=max_attempts).update(
        stage="failed", taken_by="", taken_at=None, last_error="Its bot stopped responding", failed_in=stage)
    back = stuck.filter(attempts__lt=max_attempts).update(stage=s.waits_in, taken_by="", taken_at=None)
    if failed or back:
        logger.warning("stuck stage=%s back_to_line=%d failed=%d (stuck_after_minutes=%s max_attempts=%d)", stage, back,
                       failed, minutes, max_attempts)
    return failed + back


# ---------------------------------------------------------------- folders
@traced
def folders_ready(folder_ids) -> list[IntakeFolder]:
    """Folders still in 'reading' whose images are ALL finished (read, skipped or failed)."""
    busy = (IntakeImage.objects.filter(folder_id__in=folder_ids).exclude(stage__in=IMAGE_FINISHED)
            .values_list("folder_id", flat=True).distinct())
    return list(IntakeFolder.objects.filter(id__in=folder_ids, stage="reading").exclude(id__in=busy))


@traced
def route_folder(folder: IntakeFolder, to: str, reason: str) -> bool:
    """Moves a folder out of 'reading' exactly once. If two OCR bots finish the last two
    images of the same folder at the same moment, only one of them wins this update."""
    extra = {"finished_at": timezone.now()} if to in ("done", "manual", "discard", "failed", "wrong_direction") else {}
    moved = bool(IntakeFolder.objects.filter(id=folder.id, stage="reading").update(
        stage=to, route_reason=reason[:255], **extra))
    if moved:
        logger.info("route folder=%s id=%s reading -> %s reason=%s", folder.name, folder.id, to, reason)
    return moved


# ---------------------------------------------------------------- monitoring
def record(stage: str, done: int, failed: int) -> None:
    """Adds this batch's counts to the current minute (for the speed in the UI)."""
    if not done and not failed:
        return
    minute = timezone.now().replace(second=0, microsecond=0)
    row = StageMinute.objects.filter(stage=stage, minute=minute)
    if row.update(done=F("done") + done, failed=F("failed") + failed):
        return
    try:
        StageMinute.objects.create(stage=stage, minute=minute, done=done, failed=failed)
    except IntegrityError:            # another bot created this minute's row a moment earlier
        row.update(done=F("done") + done, failed=F("failed") + failed)


def per_minute(stage: str, window: int = 5) -> float:
    since = timezone.now().replace(second=0, microsecond=0) - timedelta(minutes=window - 1)
    rows = StageMinute.objects.filter(stage=stage, minute__gte=since)
    total = rows.aggregate(n=Sum("done"))["n"] or 0
    first = rows.order_by("minute").values_list("minute", flat=True).first()
    if not total or first is None:
        return 0.0
    minutes = max((timezone.now() - first).total_seconds() / 60, 0.5)
    return round(total / minutes, 1)


def history(minutes: int = 30) -> dict:
    """Per stage, how many items were finished and failed in each of the last `minutes` minutes
    (oldest first; a quiet minute is 0). The Live flow page draws its speed bars from this."""
    now = timezone.now().replace(second=0, microsecond=0)
    times = [now - timedelta(minutes=minutes - 1 - i) for i in range(minutes)]
    found = {(stage, minute): (done, failed) for stage, minute, done, failed in
             StageMinute.objects.filter(minute__gte=times[0]).values_list("stage", "minute", "done", "failed")}
    return {"minutes": times,
            "stages": {name: {"done": [found.get((name, t), (0, 0))[0] for t in times],
                              "failed": [found.get((name, t), (0, 0))[1] for t in times]}
                       for name in BOT_STAGES}}


def live() -> dict:
    """The in-depth part of the Live flow page: how long the oldest item of every line has waited,
    what each bot holds right now, how the newest OCR calls went, where the folders read in the
    last minute were sent, and the newest folders that were read."""
    now = timezone.now()

    def age(t):
        return None if t is None else max(0, int((now - t).total_seconds()))

    stages, holding = {}, {}
    for name, s in STAGES.items():
        Model = model_of(name)
        line = Model.objects.filter(stage=s.waits_in).order_by("id")
        if s.level == "image":                      # an image has no time of its own: its folder's is used
            oldest = line.values_list("folder__discovered_at", flat=True).first()
        else:
            first = line.values_list("read_at", "discovered_at").first()
            oldest = (first[0] or first[1]) if first else None
        stages[name] = {"oldest_waiting_seconds": age(oldest)}
        label = "file_name" if s.level == "image" else "name"
        held = Model.objects.filter(stage=s.working).order_by("taken_at")
        for bot, item, taken in held.values_list("taken_by", label, "taken_at")[:500]:
            h = holding.setdefault(bot, {"stage": name, "count": 0, "oldest_seconds": age(taken), "items": []})
            h["count"] += 1
            if len(h["items"]) < 6:
                h["items"].append(item)

    calls = list(IntakeImage.objects.filter(stage="read").order_by("-id")
                 .values_list("duration_ms", "api_attempts", "confidence", "plate_number")[:200])
    times = [d for d, _, _, _ in calls if d is not None]
    sure = [c for _, _, c, plate in calls if plate and c is not None]
    ocr = {"sample": len(calls),
           "avg_ms": round(sum(times) / len(times)) if times else None,
           "slowest_ms": max(times) if times else None,
           "retried": sum(1 for _, a, _, _ in calls if a and a > 1),
           "no_plate": sum(1 for _, _, _, plate in calls if not plate),
           "avg_confidence": round(sum(sure) / len(sure), 3) if sure else None}

    routed = {name: 0 for name in OCR_ROUTES.values()}
    for route, n in (IntakeFolder.objects.filter(read_at__gte=now - timedelta(seconds=60))
                     .values_list("ocr_route").annotate(n=Count("id"))):
        if route in routed:
            routed[route] = n

    recent = [{"id": f.id, "name": f.name, "plate": f.plate, "city": f.plate_city, "confidence": f.confidence,
               "stage": f.stage, "reason": f.route_reason, "images": f.image_count, "read_at": f.read_at,
               "seconds_to_read": max(0, int((f.read_at - f.discovered_at).total_seconds()))}
              for f in IntakeFolder.objects.filter(read_at__gte=now - timedelta(minutes=30)).order_by("-read_at")[:25]]
    return {"now": now, "stages": stages, "holding": holding, "ocr": ocr, "routed_last_minute": routed,
            "recent": recent}


# The OCR decision's answer -> the short name stored in IntakeFolder.ocr_route.
# wrong_direction is not an OCR answer: the direction check (core/ocr_results.py) overrules the other four.
OCR_ROUTES = {"needs_trip": "trip", "needs_llm": "llm", "manual": "manual", "discard": "discard",
              "wrong_direction": "wrong_direction"}


def routed_folders(route: str, search: str = "", page: int = 1, size: int = 50) -> dict:
    """The folders the OCR decision sent one way (trip / llm / manual / discard / wrong_direction), newest first,
    with how many went each way and the limits the decision uses (Routes page)."""
    from .models import Folder
    counts = {name: 0 for name in OCR_ROUTES.values()}
    for name, n in IntakeFolder.objects.exclude(ocr_route="").values_list("ocr_route").annotate(n=Count("id")):
        if name in counts:
            counts[name] = n
    found = IntakeFolder.objects.filter(ocr_route=route)
    if search:
        found = found.filter(Q(name__icontains=search) | Q(plate_number__icontains=search))
    total = found.count()
    pages = max(1, -(-total // size))
    page = min(max(1, page), pages)
    rows = list(found.order_by("-read_at", "-id")[(page - 1) * size:page * size])
    results = dict(Folder.objects.filter(path__in=[f.path for f in rows]).values_list("path", "id"))
    cfg = settings_of("ocr")
    return {"route": route, "counts": counts, "count": total, "page": page, "pages": pages,
            "limits": {"trip": cfg.get("trip_if_confidence_at_least"), "llm": cfg.get("llm_if_confidence_at_least"),
                       "manual": cfg.get("manual_if_confidence_at_least")},
            "results": [{"id": f.id, "result_id": results.get(f.path), "name": f.name, "plate": f.plate,
                         "city": f.plate_city, "confidence": f.confidence, "images": f.image_count,
                         "reason": f.route_reason, "stage": f.stage, "stage_label": f.get_stage_display(),
                         "read_at": f.read_at} for f in rows]}


def line_stats() -> dict:
    """Per stage: waiting, working, failed, and finished per minute. Plus folder totals."""
    images = dict(IntakeImage.objects.values_list("stage").annotate(n=Count("id")))
    folders = dict(IntakeFolder.objects.values_list("stage").annotate(n=Count("id")))
    out = {}
    for name, s in STAGES.items():
        counts = images if s.level == "image" else folders
        out[name] = {"waiting": counts.get(s.waits_in, 0), "working": counts.get(s.working, 0),
                     "per_minute": per_minute(name)}
    out["reader"] = {"waiting": 0, "working": 0, "per_minute": per_minute("reader")}
    return {"stages": out, "images": images, "folders": folders}


# ---------------------------------------------------------------- maintenance (Pipeline page)
REOPENABLE = ("needs_llm", "needs_trip", "manual", "discard", "failed", "wrong_direction")   # folder lines a retried image may reopen


@traced
def retry(level: str, ids=None) -> dict:
    """Sends failed items back to the line of the stage they failed in, with fresh attempts.

    level "image": failed images go back to preprocessing or OCR. Their folder is re-opened
    ("reading") so it is decided again once they're through, unless its trip is done or
    being made right now (those images are left alone).
    level "folder": failed folders go back to the LLM or trip line.
    ids: only these items; None = every failed item of that level.
    """
    lines = {name: s.waits_in for name, s in STAGES.items()}
    if level == "image":
        failed = IntakeImage.objects.filter(stage="failed").exclude(
            folder__stage__in=("done", "trip_running", "llm_running"))
    elif level == "folder":
        failed = IntakeFolder.objects.filter(stage="failed")
    else:
        raise ValueError("level must be 'image' or 'folder'")
    if ids is not None:
        failed = failed.filter(id__in=list(ids))
    moved = reopened = 0
    with transaction.atomic():
        folder_ids = set(failed.values_list("folder_id", flat=True)) if level == "image" else set()
        for stage, waits_in in lines.items():
            if STAGES[stage].level != level:
                continue
            moved += failed.filter(failed_in=stage).update(
                stage=waits_in, attempts=0, failed_in="", last_error="", taken_by="", taken_at=None)
        if level == "image":
            # images failed before failed_in existed: start them from the beginning
            moved += failed.filter(failed_in="").update(stage="new", attempts=0, last_error="")
            reopened = IntakeFolder.objects.filter(id__in=folder_ids, stage__in=REOPENABLE).update(
                stage="reading", route_reason="", ocr_route="", finished_at=None)
            # OCR in Kafka mode: a folder is sent to the OCR topic only once (sent_to remembers it).
            # Forget that for these folders, or no OCR bot would ever hear about the retried images.
            IntakeFolder.objects.filter(id__in=folder_ids, stage="reading").update(sent_to="")
    if level == "image" and moved:
        _send_ready_to_ocr()              # Kafka OCR: send them now (does nothing in PostgreSQL mode)
    return {"moved": moved, "folders_reopened": reopened}


def failed_items(level: str, limit: int = 100) -> list[dict]:
    """The newest failed items with their error, for the Pipeline page."""
    if level == "image":
        rows = (IntakeImage.objects.filter(stage="failed").select_related("folder").order_by("-id")[:limit])
        return [{"id": i.id, "name": i.file_name, "folder": i.folder.name, "failed_in": i.failed_in,
                 "error": i.last_error, "attempts": i.attempts} for i in rows]
    rows = IntakeFolder.objects.filter(stage="failed").order_by("-id")[:limit]
    return [{"id": f.id, "name": f.name, "folder": f.name, "failed_in": f.failed_in,
             "error": f.last_error, "attempts": f.attempts} for f in rows]
