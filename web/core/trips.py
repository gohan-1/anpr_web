"""
Trip creation: one row (Trip) for every folder that ARRIVES at trip creation, and one Kafka message
with that row. Built the same way as manual review (core/manual_entries.py).

    open_missing()      every folder at trip creation without a row gets one: the decided plate,
                        where the plate came from (ocr / llm / manual), and low or high accuracy
    publish_unsent()    every row not sent yet goes to the trip topic, then sent_at is filled

The rule: EVERY FOLDER THAT REACHED TRIP CREATION HAS EXACTLY ONE ROW. "Reached" means its stage is
needs_trip, trip_running or done: the trip bots move a folder on within a second, so looking only
at needs_trip would miss folders. The database allows one row per folder, so many bots and the
housekeeper may call this at once.

Which plate wins:   a person's decision (manual)  >  the LLM's answer  >  what OCR read.

The database is the truth, Kafka only announces it: the row is saved first, then sent. If Kafka is
down the row waits with an empty sent_at, and the next publish_unsent() sends it.
"""
from __future__ import annotations

import logging
import os

from django.db.models import Exists, OuterRef
from django.utils import timezone

from pipeline import kafka_client as kc
from pipeline.config import load_config

from .models import IntakeFolder, ManualEntry, Trip

logger = logging.getLogger(__name__)

AT_TRIP = ("needs_trip", "trip_running", "done")       # folder stages that mean "reached trip creation"
_topic_ready = False


def trip_topic() -> str:
    return load_config()["kafka"]["topics"]["trip"]


def publishing() -> bool:
    """Are trip rows sent to Kafka? ANPR_TRIP_PUBLISH (1/0) in the env file wins over stages.trip.publish."""
    env = os.environ.get("ANPR_TRIP_PUBLISH", "").strip().lower()
    if env:
        return env in ("1", "true", "yes")
    return bool(load_config()["stages"].get("trip", {}).get("publish", False))


def _ensure_topic() -> None:
    global _topic_ready
    if not _topic_ready:                                   # once per process
        kc.ensure_topics([trip_topic()], int(load_config()["kafka"].get("partitions", 6)))
        _topic_ready = True


# ---------------------------------------------------------------- the rows
def final_plate(folder: IntakeFolder, decided: ManualEntry | None = None) -> dict:
    """The plate the trip is created with, and where it came from."""
    if decided is not None and decided.plate_number:       # a person approved or typed it
        return {"plate_number": decided.plate_number, "plate_code": decided.plate_code,
                "plate_city": decided.plate_city, "confidence": None, "plate_source": Trip.Source.MANUAL}
    if folder.llm_answered_at and folder.llm_plate_number:
        return {"plate_number": folder.llm_plate_number, "plate_code": folder.llm_plate_code,
                "plate_city": folder.llm_plate_city, "confidence": folder.llm_confidence,
                "plate_source": Trip.Source.LLM}
    return {"plate_number": folder.plate_number, "plate_code": folder.plate_code, "plate_city": folder.plate_city,
            "confidence": folder.confidence, "plate_source": Trip.Source.OCR}


def open_missing(folder_ids=None, limit: int = 500) -> int:
    """Creates the row for every folder at trip creation that has none. Returns how many were created."""
    waiting = IntakeFolder.objects.filter(stage__in=AT_TRIP).exclude(Exists(Trip.objects.filter(folder=OuterRef("pk"))))
    if folder_ids is not None:
        waiting = waiting.filter(id__in=list(folder_ids))
    folders = list(waiting.order_by("priority", "id")[:limit])       # low accuracy first
    if not folders:
        return 0
    decided = {}                                                     # folder id -> its newest decision by a person
    for entry in (ManualEntry.objects.filter(folder__in=folders, action__in=["approve", "correct"])
                  .order_by("entered_at", "id")):
        decided[entry.folder_id] = entry
    now = timezone.now()
    rows = [Trip(folder=f, created_at=now, accuracy=f.accuracy, came_from=f.route_reason,
                 **final_plate(f, decided.get(f.id))) for f in folders]
    before = Trip.objects.filter(folder__in=folders).count()
    # ignore_conflicts: if another bot created the same row a moment ago, the database keeps only one
    Trip.objects.bulk_create(rows, ignore_conflicts=True)
    created = Trip.objects.filter(folder__in=folders).count() - before
    if created:
        logger.info("trips opened=%d", created)
    return created


# ---------------------------------------------------------------- the messages
def trip_message(trip: Trip) -> dict:
    f = trip.folder
    return {
        "trip_id": trip.id, "intake_folder_id": f.id, "folder_id": f.name, "folder_path": f.path,
        "accuracy": trip.accuracy,                                   # "low" or "high"
        "plate": {"plate_number": trip.plate_number, "plate_code": trip.plate_code, "plate_city": trip.plate_city,
                  "confidence": trip.confidence, "source": trip.plate_source},
        "came_from": trip.came_from, "created_at": trip.created_at.isoformat(),
    }


def publish_unsent(trip_ids=None, limit: int = 500) -> int:
    """Sends every row with an empty sent_at to the trip topic, then fills sent_at. Returns how many.
    Does nothing unless publishing is on (stages.trip.publish or ANPR_TRIP_PUBLISH).
    Raises if Kafka can't be reached: nothing is marked as sent then, so the next call sends them.
    A crash between "sent" and "marked" sends a row twice; its trip_id tells the reader so."""
    if not publishing():
        return 0
    unsent = Trip.objects.filter(sent_at=None).select_related("folder")
    if trip_ids is not None:
        unsent = unsent.filter(id__in=list(trip_ids))
    trips = list(unsent.order_by("id")[:limit])
    if not trips:
        return 0
    from .kafka_bridge import _get_producer                  # the one producer of this process
    _ensure_topic()
    topic, producer = trip_topic(), _get_producer()
    for t in trips:
        kc.send(producer, topic, key=t.folder.name, data=trip_message(t))
    kc.flush(producer)                                       # really stored in Kafka...
    Trip.objects.filter(id__in=[t.id for t in trips], sent_at=None).update(
        sent_to=topic, sent_at=timezone.now())               # ...then remembered
    return len(trips)


def open_and_publish_safely(folder_ids=None) -> tuple[int, int]:
    """Both steps, never raises. For the places where a folder has just gone to trip creation
    (OCR bot, LLM bot) and for the housekeeper. Returns (rows created, messages sent)."""
    opened = sent = 0
    try:
        opened = open_missing(folder_ids)
        sent = publish_unsent()
    except Exception as exc:                                 # Kafka unreachable, etc.
        logger.warning("Could not finish the trip rows now (%s); the housekeeper will", exc)
    return opened, sent
