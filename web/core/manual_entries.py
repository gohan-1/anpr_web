"""
Manual review: one row (ManualEntry) for every folder that ARRIVES in the "manual" line, and one
Kafka message that says so.

    open_missing()      every folder in "manual" without an open row gets one
                        (copies what OCR read, what the LLM answered, and the reason it is in manual)
    publish_unsent()    every row not sent yet goes to the manual topic, then sent_at is filled

The rule that keeps this simple: EVERY FOLDER IN "manual" HAS EXACTLY ONE OPEN ROW (a row is
"open" while its action is empty, so until a person decided). It doesn't matter HOW the folder got
to manual (OCR unsure, LLM unsure, LLM switched off): open_missing() finds it. The database refuses
a second open row for the same folder, so many bots and the housekeeper may call this at once.

The database is the truth, Kafka only announces it: the row is saved first, then sent. If Kafka is
down the row waits with an empty sent_at, and the next publish_unsent() sends it.
"""
from __future__ import annotations

import logging

from django.db.models import Exists, OuterRef
from django.utils import timezone

from pipeline import kafka_client as kc
from pipeline.config import load_config, stage_mode

from .models import IntakeFolder, ManualEntry

logger = logging.getLogger(__name__)


_topic_ready = False


def manual_topic() -> str:
    return load_config()["kafka"]["topics"]["manual"]


def _ensure_topic() -> None:
    """Kafka here doesn't create topics by itself, and no bot reads this topic (yet) that would
    create it. So the sender does, once per process."""
    global _topic_ready
    if not _topic_ready:
        kc.ensure_topics([manual_topic()], int(load_config()["kafka"].get("partitions", 6)))
        _topic_ready = True


# ---------------------------------------------------------------- the rows
def open_missing(folder_ids=None, limit: int = 500) -> int:
    """Creates the row for every folder in "manual" that has no open row. Returns how many were created."""
    open_row = ManualEntry.objects.filter(folder=OuterRef("pk"), action="")
    waiting = IntakeFolder.objects.filter(stage="manual").exclude(Exists(open_row))
    if folder_ids is not None:
        waiting = waiting.filter(id__in=list(folder_ids))
    folders = list(waiting.order_by("priority", "id")[:limit])
    if not folders:
        return 0
    now = timezone.now()
    rows = [ManualEntry(
        folder=f, created_at=now, came_from=f.route_reason,
        ocr_plate_number=f.plate_number, ocr_plate_code=f.plate_code, ocr_plate_city=f.plate_city,
        ocr_confidence=f.confidence,
        llm_plate_number=f.llm_plate_number, llm_plate_code=f.llm_plate_code, llm_plate_city=f.llm_plate_city,
        llm_confidence=f.llm_confidence) for f in folders]
    before = ManualEntry.objects.filter(action="", folder__in=folders).count()
    # ignore_conflicts: if another bot created the same row a moment ago, the database keeps only one
    ManualEntry.objects.bulk_create(rows, ignore_conflicts=True)
    created = ManualEntry.objects.filter(action="", folder__in=folders).count() - before
    if created:
        logger.info("manual entries opened=%d", created)
    return created


# ---------------------------------------------------------------- the messages
def manual_message(entry: ManualEntry) -> dict:
    """The message for whoever does the manual entry: the folder, its images, and what the machines read."""
    f = entry.folder
    ocr = {"plate_number": entry.ocr_plate_number, "plate_code": entry.ocr_plate_code,
           "plate_city": entry.ocr_plate_city, "confidence": entry.ocr_confidence}
    llm = {"plate_number": entry.llm_plate_number, "plate_code": entry.llm_plate_code,
           "plate_city": entry.llm_plate_city, "confidence": entry.llm_confidence}
    asked_llm = bool(f.llm_answered_at)                 # False: the folder never went through the LLM
    images = f.images.exclude(is_duplicate=True).order_by("id")
    return {
        "manual_entry_id": entry.id, "intake_folder_id": f.id, "folder_id": f.name, "folder_path": f.path,
        "came_from": entry.came_from, "created_at": entry.created_at.isoformat(),
        "latest": {"source": "llm" if asked_llm else "ocr", **(llm if asked_llm else ocr)},   # the newest reading
        "ocr": ocr, "llm": llm if asked_llm else None,
        "images": [{"file_name": i.file_name, "path": i.path, "plate_number": i.plate_number,
                    "plate_code": i.plate_code, "plate_city": i.plate_city, "confidence": i.confidence}
                   for i in images],
    }


def publish_unsent(entry_ids=None, limit: int = 500) -> int:
    """Sends every row with an empty sent_at to the manual topic, then fills sent_at. Returns how many.
    Does nothing unless the manual stage is in Kafka mode (stages.manual.mode or ANPR_MANUAL_MODE).
    Raises if Kafka can't be reached: nothing is marked as sent then, so the next call sends them.
    A crash between "sent" and "marked" sends a row twice; its manual_entry_id tells the reader so."""
    if stage_mode("manual") != "kafka":
        return 0
    unsent = ManualEntry.objects.filter(sent_at=None).select_related("folder")
    if entry_ids is not None:
        unsent = unsent.filter(id__in=list(entry_ids))
    entries = list(unsent.order_by("id")[:limit])
    if not entries:
        return 0
    from .kafka_bridge import _get_producer                  # the one producer of this process
    _ensure_topic()
    topic, producer = manual_topic(), _get_producer()
    for e in entries:
        kc.send(producer, topic, key=e.folder.name, data=manual_message(e))
    kc.flush(producer)                                       # really stored in Kafka...
    ManualEntry.objects.filter(id__in=[e.id for e in entries], sent_at=None).update(
        sent_to=topic, sent_at=timezone.now())               # ...then remembered
    return len(entries)


def open_and_publish_safely(folder_ids=None) -> tuple[int, int]:
    """Both steps, never raises. For the places where a folder has just gone to manual (OCR bot,
    LLM bot) and for the housekeeper. Returns (rows created, messages sent)."""
    opened = sent = 0
    try:
        opened = open_missing(folder_ids)
        sent = publish_unsent()
    except Exception as exc:                                 # Kafka unreachable, etc.
        logger.warning("Could not finish the manual entries now (%s); the housekeeper will", exc)
    return opened, sent
