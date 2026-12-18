"""
The LLM bot in Kafka mode (ANPR_LLM_MODE=kafka). It does not call the LLM: the LLM service is a
separate program. This bot reads the service's ANSWERS and decides where each folder goes.

    OCR bot      --request-->  topic llm_requests  -->  LLM service (mock now, the real one later)
    LLM service  --answer--->  topic llm_results   -->  this bot  -->  trip creation or manual correction

    forever:
        take the next answer from my share of the result topic's partitions
        save it (LlmCall row + the folder's llm_* fields)
        plate found and confidence high enough  -> needs_trip
        otherwise                               -> manual
        the service said ok=false               -> asked again (max_attempts times), then failed
        commit the message (only after everything is saved)

An answer changes a folder only if the folder still waits for exactly that request. A late answer,
a repeated one, or one for a folder that was switched to manual in the meantime is saved in LlmCall
and otherwise ignored.

Every LLM bot joins the same consumer group, so Kafka shares the partitions between them.
"""
from __future__ import annotations

import json
import time

from django.db.models import F
from django.utils import timezone

from core import stage_queue, trips
from core.kafka_bridge import LLM_SERVICE, llm_topics, publish_llm_safely
from core.manual_entries import open_and_publish_safely
from core.models import Bot, IntakeFolder, LlmCall
from pipeline import kafka_client as kc
from pipeline.config import DEFAULT_STAGE_SETTINGS

from .kafka_stage import KafkaStageBot
from .runner import BaseBot, log


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def decide(plate_number: str, confidence, limit: float) -> tuple[str, str]:
    """Where a folder goes after the LLM's answer, and why."""
    if not plate_number:
        return "manual", "LLM found no plate"
    if confidence is None or confidence < limit:
        shown = "no confidence" if confidence is None else f"confidence {confidence:.2f}"
        return "manual", f"LLM not sure: {shown} is under {limit:.2f}"
    return "needs_trip", f"LLM read {plate_number} with confidence {confidence:.2f}"


class KafkaLlmBot(BaseBot):
    dead_letter = KafkaStageBot.dead_letter          # bad messages go to the failed topic, with the reason

    def __init__(self, name: str):
        super().__init__(name, "llm")
        k = self.cfg["kafka"]
        self.topic = llm_topics()[1]
        self.failed_topic = k["topics"]["failed"]
        self.group = k.get("groups", {}).get("llm", "anpr-llm")
        self.partitions = int(k.get("partitions", 6))
        self.scfg = stage_queue.settings_of("llm")

    def run(self) -> None:
        self.register()
        log(self.bot_id, f"Kafka mode: group {self.group}, answers from {self.topic}, Kafka at {kc.servers()}")
        kc.ensure_topics([*llm_topics(), self.failed_topic], self.partitions)
        consumer = kc.make_consumer(self.group, [self.topic])
        producer = kc.make_producer()
        try:
            while not self.should_stop():
                self.scfg = stage_queue.settings_of("llm")          # changes on the Pipeline page apply here
                msg = consumer.poll(1.0)
                if msg is None:
                    self.set_task(f"Waiting for answers on {self.topic}")
                    continue
                if msg.error():
                    log(self.bot_id, f"Kafka: {msg.error()}", "warning")
                    time.sleep(1)
                    continue
                self.handle(msg, producer)
                consumer.commit(message=msg, asynchronous=False)     # only after the answer is saved
        finally:
            consumer.close()
            producer.flush(10)
            self.shutdown()

    def handle(self, msg, producer) -> str:
        """Saves one answer and routes its folder. Returns what happened (for the log and the tests):
        bad / ignored / asked_again / failed / needs_trip / manual."""
        try:
            data = json.loads(msg.value())
            request_id, folder_id = str(data["request_id"]), int(data["intake_folder_id"])
        except (ValueError, KeyError, TypeError) as exc:
            self.dead_letter(msg, producer, f"Not a valid llm answer: {type(exc).__name__}: {exc}")
            return "bad"
        folder = IntakeFolder.objects.filter(pk=folder_id).first()
        if folder is None:
            self.dead_letter(msg, producer, f"No intake folder with id {folder_id}")
            return "bad"
        self.set_task(f"Answer for folder {folder.name} (partition {msg.partition()}, offset {msg.offset()})")

        ok = data.get("ok") is True
        answer = {"plate_number": str(data.get("plate_number") or "")[:32], "plate_code": str(data.get("plate_code") or "")[:32],
                  "plate_city": str(data.get("plate_city") or "")[:32], "confidence": _number(data.get("confidence"))}
        error = str(data.get("error") or "")
        now = timezone.now()
        duration = _number(data.get("duration_ms"))
        LlmCall.objects.filter(request_id=request_id).update(      # kept for every answer, also an ignored one
            answered_at=now, bot=self.name, ok=ok, model=str(data.get("model") or "")[:80],
            duration_ms=int(duration) if duration is not None and duration >= 0 else None,
            raw_response=data, error=error, **answer)

        if folder.stage != "llm_running" or folder.taken_by != LLM_SERVICE or folder.llm_request_id != request_id:
            log(self.bot_id, f"Answer {request_id} for folder {folder.name} ignored: the folder is in "
                             f"'{folder.stage}' and waits for '{folder.llm_request_id or 'nothing'}'")
            return "ignored"

        if not ok:
            error = error or "The LLM service answered ok=false"
            to = stage_queue.fail("llm", folder, LLM_SERVICE, error, self.scfg["max_attempts"])
            stage_queue.record("llm", 0, 1)
            Bot.objects.filter(pk=self.bot_id).update(failed=F("failed") + 1, last_error=error[:2000])
            if to == "needs_llm":
                publish_llm_safely([folder.id])                       # ask again now
                return "asked_again"
            return "failed"

        limit = self.scfg.get("trip_if_confidence_at_least", DEFAULT_STAGE_SETTINGS["llm"]["trip_if_confidence_at_least"])
        to, reason = decide(answer["plate_number"], answer["confidence"], limit)
        moved = stage_queue.finish("llm", folder, LLM_SERVICE, to, route_reason=reason[:255], llm_answered_at=now,
                                   **{f"llm_{k}": v for k, v in answer.items()})
        if not moved:                                                 # another LLM bot was faster (same answer twice)
            return "ignored"
        stage_queue.record("llm", 1, 0)
        Bot.objects.filter(pk=self.bot_id).update(processed=F("processed") + 1)
        if to == "manual":                    # the LLM was not sure: a person must look
            open_and_publish_safely([folder.id])
        elif to == "needs_trip":              # the LLM was sure: save the trip row and announce it
            trips.open_and_publish_safely([folder.id])
        from core.verification_log import open_safely as record_decision     # the verification server's record
        record_decision([folder.id])
        return to
