"""
A stage bot in Kafka mode (today: OCR). Gets one FOLDER per message from its topic,
instead of a batch of images from the PostgreSQL line.

    forever:
        message {"intake_folder_id": 42, ...}  from my share of the topic's partitions
        take that folder's images that still need this stage
        process them + save the results         <- the SAME process() and save() as the
                                                   PostgreSQL-mode StageBot, so your OCR
                                                   call, readings and folder routing run unchanged
        failed images are retried at once, up to max_attempts, then marked failed
        COMMIT                                  only now is the message done

A crash before the commit: Kafka gives the folder to another bot of the group, which
redoes only the images not finished yet. Every bot of the stage joins the same group,
so Kafka shares the partitions: 3 OCR bots, 6 partitions -> 2 partitions each.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from django.db.models import F

from core import stage_queue
from core.models import Bot, IntakeFolder
from pipeline import kafka_client as kc

from .runner import StageBot, log


class KafkaStageBot(StageBot):
    def __init__(self, name: str, stage: str):
        super().__init__(name, stage)
        k = self.cfg["kafka"]
        self.topic = k["topics"][stage]
        self.failed_topic = k["topics"]["failed"]
        self.group = k.get("groups", {}).get(stage, f"anpr-{stage}")
        self.partitions = int(k.get("partitions", 6))

    def run(self) -> None:
        self.register()
        log(self.bot_id, f"Kafka mode: group {self.group}, topic {self.topic}, Kafka at {kc.servers()}")
        # Images still held under my name come from my previous run (stopped or killed in the middle).
        # Give them back now: otherwise they look held by a LIVE bot, and whoever gets their folder's
        # message waits stuck_after_minutes for them, without polling, which blocks the whole group.
        if back := stage_queue.reclaim(self.stage, self.name, self.scfg["max_attempts"]):
            log(self.bot_id, f"Gave back {back} item(s) held by my previous run", "warning")
        kc.ensure_topics([self.topic, self.failed_topic], self.partitions)
        consumer = kc.make_consumer(self.group, [self.topic])
        producer = kc.make_producer()
        handled = 0
        try:
            while not self.should_stop():
                self.scfg = stage_queue.settings_of(self.stage)    # changes on the Pipeline page apply here
                if not self.refresh_account():                     # also applies the bot's rate limit
                    self.set_task("Waiting: this OCR bot has no API account (set it on the Bots page)")
                    self.nap(self.pipe["idle_sleep_seconds"] * 5)
                    continue
                msg = consumer.poll(1.0)
                if msg is None:
                    self.set_task(f"Waiting for folders on {self.topic}")
                    continue
                if msg.error():
                    log(self.bot_id, f"Kafka: {msg.error()}", "warning")
                    time.sleep(1)
                    continue
                handled += 1
                if self.handle(msg, producer, handled):
                    consumer.commit(message=msg, asynchronous=False)    # only after the folder is saved
        finally:
            consumer.close()
            producer.flush(10)
            self.shutdown()

    def handle(self, msg, producer, batch_no: int) -> bool:
        """Returns True when the message is done and may be committed. False = the bot was
        stopped while waiting for another bot: not committed, Kafka delivers it again."""
        try:
            data = json.loads(msg.value())
            folder_id = int(data["intake_folder_id"])
        except (ValueError, KeyError, TypeError) as exc:
            self.dead_letter(msg, producer, f"Not a valid {self.stage} message: {type(exc).__name__}: {exc}")
            return True
        folder = IntakeFolder.objects.filter(pk=folder_id).only("name").first()
        if folder is None:
            self.dead_letter(msg, producer, f"No intake folder with id {folder_id}")
            return True
        self.set_task(f"Folder {folder.name} (partition {msg.partition()}, offset {msg.offset()})")
        attempt = 0
        while attempt < self.scfg["max_attempts"]:
            items = stage_queue.take_folder_images(self.stage, self.name, folder_id, self.scfg["stuck_after_minutes"])
            if not items:
                if not stage_queue.folder_images_held(self.stage, folder_id):
                    break                       # nothing (left) to do: finished, or a duplicate message
                # A live bot holds some of its images (the message was delivered twice). Wait
                # until it finishes them, or dies and they become takeable: committing now
                # would leave them with no message if that bot dies.
                if self.should_stop():
                    return False
                time.sleep(2)
                continue
            attempt += 1
            if attempt > 1:
                time.sleep(min(2 * (attempt - 1), 10))                # short pause before a retry
            outcomes = self.process(items, batch_no)
            self.save(items, outcomes)          # saves results, retries failed ones, routes the folder
        return True

    def dead_letter(self, msg, producer, reason: str) -> None:
        raw = msg.value() or b""
        kc.send(producer, self.failed_topic, key=(msg.key() or b"").decode(errors="replace"), data={
            "reason": reason, "topic": msg.topic(), "partition": msg.partition(), "offset": msg.offset(),
            "message": raw.decode(errors="replace")[:5000], "bot": self.name,
            "at": datetime.now(timezone.utc).isoformat()})
        kc.flush(producer)
        Bot.objects.filter(pk=self.bot_id).update(failed=F("failed") + 1, last_error=reason[:2000])
        log(self.bot_id, f"Message at partition {msg.partition()} offset {msg.offset()} "
                         f"sent to {self.failed_topic}: {reason}", "error")