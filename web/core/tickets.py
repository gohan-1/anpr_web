"""
The ticket pages: every folder ("ticket") by what happened to it, one page per type.

    trip      a trip was made for it        (it has a Trip row; the plate came from OCR, the LLM or a person)
    llm       OCR sent it to the LLM        (ocr_route = llm)
    manual    it came to manual review      (it has a ManualEntry row; from OCR or after the LLM)
    discard   OCR discarded it              (ocr_route = discard)
    wrong_direction   the car drove the wrong way for its gate   (it has a WrongDirection row)
    failed    it failed and was given up    (stage = failed)

The types tell WHAT HAPPENED, so a ticket can be on two pages: a folder the LLM read is on the LLM
page and also on the Trip page (the LLM was sure) or the Manual review page (it was not).

    overview()        every type: how many, today, the last 14 days
    listing(...)      one page of one type, with its own columns, sub-filters and numbers
    detail(id)        one ticket: its images with what OCR read, the LLM requests, the manual
                      visits, the trip, and a timeline
"""
from __future__ import annotations

from datetime import datetime, time, timedelta

from django.db.models import Count, Q
from django.db.models.functions import TruncDate
from django.utils import timezone

from .models import IntakeFolder, IntakeImage, LlmCall, ManualEntry, Trip, WrongDirection

PAGE_SIZE = 50
DAYS = 14
TYPES = {
    "trip": "Trip",
    "llm": "LLM",
    "manual": "Manual review",
    "discard": "Discarded",
    "wrong_direction": "Wrong direction",
    "failed": "Failed",
}
# type -> (the rows of that page, the date a row is counted on, how to reach the folder from a row)
WAITING_LLM = ("needs_llm", "llm_running")
AFTER_TRIP = ("needs_trip", "trip_running", "done")


def _rows(kind: str):
    if kind == "trip":
        return Trip.objects.select_related("folder"), "created_at", "folder__"
    if kind == "manual":
        return ManualEntry.objects.select_related("folder"), "created_at", "folder__"
    if kind == "llm":
        return IntakeFolder.objects.filter(ocr_route="llm"), "read_at", ""
    if kind == "discard":
        return IntakeFolder.objects.filter(ocr_route="discard"), "read_at", ""
    if kind == "wrong_direction":
        return WrongDirection.objects.select_related("folder"), "created_at", "folder__"
    if kind == "failed":
        return IntakeFolder.objects.filter(stage="failed"), "discovered_at", ""
    raise ValueError("type must be one of: " + ", ".join(TYPES) + ".")


# The sub-filters of each page: key -> (label, filter)
SUBS = {
    "trip": {
        "ocr": ("Plate from OCR", Q(plate_source="ocr")),
        "llm": ("Plate from the LLM", Q(plate_source="llm")),
        "manual": ("Plate from a person", Q(plate_source="manual")),
        "unsent": ("Not sent yet", Q(sent_at__isnull=True)),
    },
    "llm": {
        "waiting": ("Waiting for the LLM", Q(stage__in=WAITING_LLM)),
        "to_trip": ("LLM was sure: trip", Q(stage__in=AFTER_TRIP)),
        "to_manual": ("LLM not sure: manual", Q(stage="manual")),
    },
    "manual": {
        "open": ("Waiting for a person", Q(action="")),
        "approve": ("Approved", Q(action="approve")),
        "correct": ("Corrected", Q(action="correct")),
        "reject": ("No readable plate", Q(action="reject")),
    },
    "discard": {
        "no_plate": ("No plate found", Q(plate_number="")),
        "low": ("Confidence too low", ~Q(plate_number="")),
    },
    "wrong_direction": {
        "exit": ("At an exit gate", Q(is_exit=True)),
        "entry": ("At an entry gate", Q(is_exit=False)),
        "no_plate": ("No plate read", Q(plate_number="")),
    },
    "failed": {
        "llm": ("Failed in the LLM", Q(failed_in="llm")),
        "trip": ("Failed in trip", Q(failed_in="trip")),
    },
}


def _plate(code, number, city, confidence=None) -> dict:
    return {"code": code or "", "number": number or "", "city": city or "", "confidence": confidence}


def _site(folder: IntakeFolder) -> dict:
    """Where and when the pictures were taken, from the folder's .json file. "" = the file does not say."""
    return {"location": folder.location, "location_id": folder.location_id, "entrance": folder.entrance,
            "access_point_id": folder.access_point_id, "camera_ip": folder.camera_ip, "event_time": folder.event_time,
            "direction": folder.direction, "gate": "" if folder.is_exit is None else "exit" if folder.is_exit else "entry",
            "camera_plate": {**_plate(folder.camera_plate_code, folder.camera_plate_number, folder.camera_plate_city,
                                      _camera_confidence(folder.camera_confidence)),
                             "message": folder.camera_message}}


def _camera_confidence(text: str):
    """The camera writes its confidence as text, 0-100 ("100") or nothing: as 0..1 like our OCR, or None."""
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value / 100 if value > 1 else value


def _day_start(days_ago: int = 0):
    today = timezone.localdate() - timedelta(days=days_ago)
    return timezone.make_aware(datetime.combine(today, time.min))


def _per_day(rows, date_field: str) -> list[dict]:
    """How many rows on each of the last DAYS days, oldest first, days without rows included."""
    since = _day_start(DAYS - 1)
    counted = dict(rows.filter(**{f"{date_field}__gte": since}).annotate(day=TruncDate(date_field))
                   .values_list("day").annotate(n=Count("id")))
    first = timezone.localdate() - timedelta(days=DAYS - 1)
    return [{"day": str(first + timedelta(days=i)), "count": counted.get(first + timedelta(days=i), 0)}
            for i in range(DAYS)]


def _numbers(kind: str) -> dict:
    rows, date_field, _ = _rows(kind)
    return {"total": rows.count(),
            "today": rows.filter(**{f"{date_field}__gte": _day_start()}).count(),
            "last_7_days": rows.filter(**{f"{date_field}__gte": _day_start(6)}).count(),
            "subs": [{"key": key, "label": label, "count": rows.filter(q).count()}
                     for key, (label, q) in SUBS[kind].items()]}


def direction_numbers() -> dict:
    """How many folders have a direction in their .json file, and what the check said about them.

        folders             every registered folder
        with_direction      the file names a direction: these are checked
        without_direction   the file has none: never checked
        right, wrong        of those with a direction, once OCR is through
        waiting             of those with a direction, still being read (not checked yet)

    with_direction = right + wrong + waiting. "right" also counts folders decided while the check
    was switched off, or before it existed: they have a direction and were not stopped."""
    folders = IntakeFolder.objects.count()
    with_direction = IntakeFolder.objects.exclude(direction="")
    having = with_direction.count()
    wrong = WrongDirection.objects.count()
    waiting = with_direction.filter(stage="reading").count()
    share = lambda part, whole: round(part / whole, 4) if whole else None      # noqa: E731
    return {"folders": folders, "with_direction": having, "without_direction": folders - having,
            "right": max(0, having - wrong - waiting), "wrong": wrong, "waiting": waiting,
            "with_direction_share": share(having, folders), "wrong_share": share(wrong, having)}


def overview() -> dict:
    """Every type with its numbers and its last 14 days (Tickets page)."""
    types = []
    for kind, label in TYPES.items():
        rows, date_field, _ = _rows(kind)
        types.append({"type": kind, "label": label, **_numbers(kind), "daily": _per_day(rows, date_field)})
    folders = IntakeFolder.objects.count()
    in_progress = IntakeFolder.objects.filter(stage__in=("reading", *WAITING_LLM, "needs_trip", "trip_running")).count()
    return {"folders": folders, "in_progress": in_progress, "types": types, "direction": direction_numbers()}


# ---------------------------------------------------------------- one page of one type
def _row(kind: str, row) -> dict:
    folder = row if isinstance(row, IntakeFolder) else row.folder
    base = {"id": folder.id, "name": folder.name, "accuracy": folder.accuracy, "images": folder.image_count,
            "stage": folder.stage, "stage_label": folder.get_stage_display(), "site": _site(folder),
            "ocr": _plate(folder.plate_code, folder.plate_number, folder.plate_city, folder.confidence)}
    if kind == "trip":
        return {**base, "key": f"trip-{row.id}", "at": row.created_at,
                "plate": _plate(row.plate_code, row.plate_number, row.plate_city, row.confidence),
                "source": row.plate_source, "source_label": row.get_plate_source_display(),
                "reason": row.came_from, "sent_at": row.sent_at}
    if kind == "manual":
        return {**base, "key": f"manual-{row.id}", "at": row.created_at, "reason": row.came_from,
                "ocr": _plate(row.ocr_plate_code, row.ocr_plate_number, row.ocr_plate_city, row.ocr_confidence),
                "llm": _plate(row.llm_plate_code, row.llm_plate_number, row.llm_plate_city, row.llm_confidence),
                "action": row.action, "action_label": row.get_action_display() if row.action else "",
                "plate": _plate(row.plate_code, row.plate_number, row.plate_city),
                "entered_by": row.entered_by, "entered_at": row.entered_at}
    if kind == "llm":
        outcome = ("waiting" if folder.stage in WAITING_LLM else "to_trip" if folder.stage in AFTER_TRIP
                   else "to_manual" if folder.stage == "manual" else folder.stage)
        return {**base, "key": f"llm-{folder.id}", "at": folder.read_at, "reason": folder.route_reason,
                "llm": _plate(folder.llm_plate_code, folder.llm_plate_number, folder.llm_plate_city, folder.llm_confidence),
                "asked_at": folder.llm_asked_at, "answered_at": folder.llm_answered_at, "outcome": outcome}
    if kind == "discard":
        return {**base, "key": f"discard-{folder.id}", "at": folder.read_at, "reason": folder.route_reason}
    if kind == "wrong_direction":
        return {**base, "key": f"wrong-direction-{row.id}", "at": row.created_at, "reason": row.came_from,
                "direction": row.direction, "is_exit": row.is_exit, "gate": "exit" if row.is_exit else "entry",
                "expected": row.expected,
                "plate": _plate(row.plate_code, row.plate_number, row.plate_city, row.confidence)}
    return {**base, "key": f"failed-{folder.id}", "at": folder.discovered_at, "failed_in": folder.failed_in,
            "error": folder.last_error, "attempts": folder.attempts}


def _parse_day(text: str | None):
    if not text:
        return None
    try:
        return timezone.make_aware(datetime.combine(datetime.strptime(text, "%Y-%m-%d").date(), time.min))
    except ValueError:
        raise ValueError("Dates look like 2026-12-09.")


def listing(kind: str, sub: str = "", search: str = "", page: int = 1, day_from: str = "", day_to: str = "") -> dict:
    """One page of one ticket type, newest first, with the type's numbers.
    sub: one of the type's sub-filters. search: part of a folder name, plate number, location, gate or camera.
    day_from / day_to: 2026-12-09, both days included."""
    rows, date_field, to_folder = _rows(kind)
    if sub:
        if sub not in SUBS[kind]:
            raise ValueError("sub must be one of: " + ", ".join(SUBS[kind]) + ".")
        rows = rows.filter(SUBS[kind][sub][1])
    if search:
        match = Q(**{f"{to_folder}name__icontains": search}) | Q(plate_number__icontains=search)
        if to_folder:                                    # also the plate OCR read, not only the final one
            match |= Q(**{f"{to_folder}plate_number__icontains": search})
        for field in ("location", "entrance", "camera_ip"):          # where the pictures were taken
            match |= Q(**{f"{to_folder}{field}__icontains": search})
        rows = rows.filter(match)
    start, end = _parse_day(day_from), _parse_day(day_to)
    if start:
        rows = rows.filter(**{f"{date_field}__gte": start})
    if end:
        rows = rows.filter(**{f"{date_field}__lt": end + timedelta(days=1)})
    total = rows.count()
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(1, page), pages)
    found = rows.order_by(f"-{date_field}", "-id")[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
    return {"type": kind, "label": TYPES[kind], "numbers": _numbers(kind), "count": total, "page": page,
            "pages": pages, "results": [_row(kind, r) for r in found],
            **({"direction": direction_numbers()} if kind == "wrong_direction" else {})}


# ---------------------------------------------------------------- one ticket
def detail(folder_id: int) -> dict:
    """Everything about one ticket. Raises LookupError when there is no such folder."""
    folder = IntakeFolder.objects.filter(pk=folder_id).first()
    if folder is None:
        raise LookupError("No such ticket.")
    images = [{"id": i.id, "file_name": i.file_name, "stage": i.stage, "stage_label": i.get_stage_display(),
               "duplicate": i.is_duplicate, "plate": _plate(i.plate_code, i.plate_number, i.plate_city, i.confidence),
               "seconds": round(i.duration_ms / 1000, 2) if i.duration_ms is not None else None,
               "read_by": i.read_by, "error": i.last_error}
              for i in IntakeImage.objects.filter(folder=folder).order_by("id")]
    llm_calls = [{"request_id": c.request_id, "attempt": c.attempt, "asked_at": c.asked_at, "answered_at": c.answered_at,
                  "ok": c.ok, "plate": _plate(c.plate_code, c.plate_number, c.plate_city, c.confidence),
                  "model": c.model, "error": c.error}
                 for c in LlmCall.objects.filter(folder=folder).order_by("asked_at")]
    visits = [_row("manual", m) for m in ManualEntry.objects.filter(folder=folder).select_related("folder").order_by("created_at")]
    trip = Trip.objects.filter(folder=folder).select_related("folder").first()
    wrong = WrongDirection.objects.filter(folder=folder).select_related("folder").first()
    types = [kind for kind, on in (("trip", trip is not None), ("llm", folder.ocr_route == "llm"), ("manual", bool(visits)),
                                   ("discard", folder.ocr_route == "discard"), ("wrong_direction", wrong is not None),
                                   ("failed", folder.stage == "failed")) if on]
    # what happened, in order
    events = [(folder.discovered_at, "Registered", f"{folder.image_count} images, {folder.get_accuracy_display().lower()}"),
              (folder.read_at, "OCR finished", folder.route_reason or "all images read")]
    for c in llm_calls:
        events.append((c["asked_at"], "LLM asked", f"request {c['attempt']}"))
        if c["answered_at"]:
            said = (f"{c['plate']['code']} {c['plate']['number']}".strip() or "no plate") if c["ok"] else (c["error"] or "failed")
            events.append((c["answered_at"], "LLM answered", said))
    for m in visits:
        events.append((m["at"], "Came to manual review", m["reason"]))
        if m["entered_at"]:
            plate = f"{m['plate']['code']} {m['plate']['number']}".strip()
            events.append((m["entered_at"], f"A person decided ({m['entered_by'] or 'unknown'})",
                           f"{m['action_label']}{': ' + plate if plate else ''}"))
    if trip:
        events.append((trip.created_at, "Trip data made", f"{trip.plate_code} {trip.plate_number}".strip()
                       + f", {trip.get_plate_source_display().lower()}"))
        if trip.sent_at:
            events.append((trip.sent_at, "Trip sent", trip.sent_to))
    if wrong:
        events.append((wrong.created_at, "Stopped: wrong direction",
                       f'"{wrong.direction}" at an {"exit" if wrong.is_exit else "entry"} gate, right there: {wrong.expected}'))
    if folder.stage == "failed":
        events.append((folder.finished_at or folder.taken_at, f"Failed in {folder.failed_in or 'a stage'}", folder.last_error))
    timeline = [{"at": at, "what": what, "note": note or ""} for at, what, note in events if at]
    timeline.sort(key=lambda e: e["at"])
    return {
        "id": folder.id, "name": folder.name, "path": folder.path, "source": folder.source, "accuracy": folder.accuracy,
        "stage": folder.stage, "stage_label": folder.get_stage_display(), "types": types, "site": _site(folder),
        "route": folder.ocr_route, "reason": folder.route_reason,
        "ocr": _plate(folder.plate_code, folder.plate_number, folder.plate_city, folder.confidence),
        "llm": _plate(folder.llm_plate_code, folder.llm_plate_number, folder.llm_plate_city, folder.llm_confidence),
        "trip": _row("trip", trip) if trip else None,
        # from the folder's .json file; empty when the file has no direction (then it is not checked)
        "direction": folder.direction, "is_exit": folder.is_exit,
        "wrong_direction": _row("wrong_direction", wrong) if wrong else None,
        "failed_in": folder.failed_in, "error": folder.last_error,
        "images": images, "llm_calls": llm_calls, "manual": visits, "timeline": timeline,
    }
