"""
Publishes folders to the OCR topic once they're ready, for OCR bots in Kafka mode.

A folder is READY FOR OCR when none of its images still waits for (or is in) preprocessing,
and at least one is cleaned. With preprocessing switched off, that's right after the reader
registers it. With preprocessing on, it's when its last image has been cleaned.

    publish_ready_for_ocr()            the housekeeper calls this regularly (any reader mode)
    publish_ready_for_ocr([folder_id]) the Kafka reader calls this right after registering

Each folder remembers the topic it was sent to (IntakeFolder.sent_to), so it's published once.
If a crash still causes a duplicate message, the OCR bot handles it harmlessly.
"""
from __future__ import annotations

import logging

from django.db.models import Exists, OuterRef

from pipeline import kafka_client as kc
from pipeline.config import load_config, stage_mode

from .models import IntakeFolder, IntakeImage

_producer = None


def _get_producer():
    global _producer
    if _producer is None:                     # one producer per process, created on first use
        _producer = kc.make_producer()
    return _producer


def ocr_topic() -> str:
    return load_config()["kafka"]["topics"]["ocr"]


def folders_ready_for_ocr(folder_ids=None, limit: int = 500):
    topic = ocr_topic()
    not_ready = IntakeImage.objects.filter(folder=OuterRef("pk"), stage__in=["new", "preprocessing"])
    has_cleaned = IntakeImage.objects.filter(folder=OuterRef("pk"), stage="cleaned")
    qs = (IntakeFolder.objects.filter(stage="reading").exclude(sent_to=topic)
          .filter(Exists(has_cleaned)).exclude(Exists(not_ready)))
    if folder_ids is not None:
        qs = qs.filter(id__in=folder_ids)
    return list(qs.order_by("priority", "id")[:limit])     # low accuracy first


def publish_ready_for_ocr(folder_ids=None, limit: int = 500) -> int:
    """Sends every ready folder to the OCR topic. Returns how many were sent.
    Does nothing unless OCR runs in Kafka mode."""
    if stage_mode("ocr") != "kafka":
        return 0
    folders = folders_ready_for_ocr(folder_ids, limit)
    if not folders:
        return 0
    topic, producer = ocr_topic(), _get_producer()
    for f in folders:
        kc.send(producer, topic, key=f.name, data={
            "intake_folder_id": f.id, "folder_id": f.name, "accuracy": f.accuracy, "priority": f.priority})
    kc.flush(producer)                                     # really stored in Kafka...
    IntakeFolder.objects.filter(id__in=[f.id for f in folders]).update(sent_to=topic)   # ...then remembered
    return len(folders)


def publish_ready_safely(folder_ids=None, batch: int = 500) -> int:
    """Like publish_ready_for_ocr, but sends EVERY ready folder (in batches) and never raises.
    Used where publishing is a bonus, not the main job: when a preprocess bot finishes a folder,
    or when preprocessing is switched off. If Kafka is down, the housekeeper sends them later."""
    sent = 0
    try:
        while True:
            n = publish_ready_for_ocr(folder_ids, batch)
            sent += n
            if folder_ids is not None or n < batch:
                return sent
    except Exception as exc:                       # Kafka unreachable, etc.
        logging.getLogger(__name__).warning("Could not send folders to OCR now (%s); the housekeeper will", exc)
        return sent
