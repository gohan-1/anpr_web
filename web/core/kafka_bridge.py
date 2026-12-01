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

from django.db.models import Exists, F, OuterRef
from django.utils import timezone

from pipeline import kafka_client as kc
from pipeline.config import load_config, stage_mode

from . import stage_queue
from .models import IntakeFolder, IntakeImage, LlmCall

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


# ---------------------------------------------------------------- LLM requests (LLM in Kafka mode)
# A folder waiting for the LLM ("needs_llm") gets ONE request on the request topic and moves to
# "llm_running": asked, waiting for the answer. The LLM service (not our code) reads the request and
# puts its answer on the result topic, where an LLM bot reads it (bots/kafka_llm.py).
#
# Asked again by themselves, because they are back in "needs_llm":
#   no answer for stuck_after_minutes (housekeeping returns it) / the answer said ok=false / Retry was pressed
LLM_SERVICE = "llm-service"          # taken_by of a folder that waits for the LLM service's answer


def llm_topics() -> tuple[str, str]:
    topics = load_config()["kafka"]["topics"]
    return topics["llm_requests"], topics["llm_results"]


def llm_request(folder: IntakeFolder, request_id: str, attempt: int) -> dict:
    """The message for the LLM service: the folder, where its images are, and what OCR read."""
    images = folder.images.exclude(is_duplicate=True).order_by("id")
    return {
        "request_id": request_id, "intake_folder_id": folder.id, "folder_id": folder.name,
        "folder_path": folder.path, "attempt": attempt, "sent_at": timezone.now().isoformat(),
        "ocr": {"plate_number": folder.plate_number, "plate_code": folder.plate_code,
                "plate_city": folder.plate_city, "confidence": folder.confidence},
        "images": [{"file_name": i.file_name, "path": i.path, "plate_number": i.plate_number,
                    "plate_code": i.plate_code, "plate_city": i.plate_city, "confidence": i.confidence}
                   for i in images],
    }


def publish_ready_for_llm(folder_ids=None, limit: int = 200) -> int:
    """Sends a request for every folder waiting for the LLM. Returns how many were sent.
    Does nothing unless the LLM runs in Kafka mode and is switched on."""
    if stage_mode("llm") != "kafka" or not stage_queue.is_enabled("llm"):
        return 0
    waiting = IntakeFolder.objects.filter(stage="needs_llm")
    if folder_ids is not None:
        waiting = waiting.filter(id__in=list(folder_ids))
    folders = list(waiting.order_by("priority", "id")[:limit])
    if not folders:
        return 0
    topic, producer = llm_topics()[0], _get_producer()
    claimed, request_ids = [], []
    try:
        for f in folders:
            now = timezone.now()
            # Claim it first: many OCR bots and the housekeeper run this, only one of them wins the folder.
            if not IntakeFolder.objects.filter(id=f.id, stage="needs_llm").update(
                    stage="llm_running", taken_by=LLM_SERVICE, taken_at=now, attempts=F("attempts") + 1,
                    llm_asked_at=now, sent_to=topic):
                continue
            claimed.append(f.id)
            attempt = LlmCall.objects.filter(folder=f).count() + 1
            request_id = f"{f.id}-{attempt}"
            IntakeFolder.objects.filter(id=f.id).update(llm_request_id=request_id)
            LlmCall.objects.create(folder=f, request_id=request_id, attempt=attempt, asked_at=now)
            request_ids.append(request_id)
            kc.send(producer, topic, key=f.name, data=llm_request(f, request_id, attempt))
        kc.flush(producer)                                  # really stored in Kafka
    except Exception:
        # Not sent (Kafka down): put them back in the line as if nothing happened, and say so.
        IntakeFolder.objects.filter(id__in=claimed, stage="llm_running", taken_by=LLM_SERVICE).update(
            stage="needs_llm", taken_by="", taken_at=None, attempts=F("attempts") - 1, llm_request_id="")
        LlmCall.objects.filter(request_id__in=request_ids).delete()
        raise
    return len(claimed)


def publish_llm_safely(folder_ids=None) -> int:
    """Like publish_ready_for_llm, but never raises: if Kafka is down, the housekeeper asks later."""
    try:
        return publish_ready_for_llm(folder_ids)
    except Exception as exc:
        logging.getLogger(__name__).warning("Could not ask the LLM now (%s); the housekeeper will", exc)
        return 0
