"""
OCR in Kafka mode: the bridge that publishes ready folders, and the Kafka OCR bot.
No Kafka server needed: sends are captured, messages are fakes.
Run: python manage.py test core.test_kafka_ocr
"""
import json
import os
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from core import kafka_bridge, stage_queue
from core.models import Bot, IntakeFolder, IntakeImage

KAFKA_OCR = patch.dict(os.environ, {"ANPR_OCR_MODE": "kafka"})


def make_folder(name="car", images=3, stage="cleaned", priority=1):
    folder = IntakeFolder.objects.create(path=f"/d/{name}", name=name, source="t", accuracy="low",
                                         priority=priority, image_count=images)
    IntakeImage.objects.bulk_create([
        IntakeImage(folder=folder, file_name=f"cam_{i}.jpg", path=f"/d/{name}/cam_{i}.jpg", size_bytes=1,
                    sha256=f"{name}{i}", modified_at=timezone.now(), priority=priority, stage=stage)
        for i in range(images)])
    return folder


class Captured:
    """Replaces kafka_client.send/flush/make_producer: records what would be sent."""
    def __init__(self):
        self.sent = []

    def __enter__(self):
        self.patches = [patch("pipeline.kafka_client.send", side_effect=lambda p, t, key, data: self.sent.append((t, key, data))),
                        patch("pipeline.kafka_client.flush"),
                        patch("pipeline.kafka_client.ensure_topics", return_value=[]),
                        patch("pipeline.kafka_client.make_producer", return_value=object())]
        for p in self.patches:
            p.start()
        kafka_bridge._producer = None
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()
        kafka_bridge._producer = None


class BridgeTests(TestCase):
    @KAFKA_OCR
    def test_ready_folders_are_published_once_low_accuracy_first(self):
        high = make_folder("high", priority=2)
        low = make_folder("low", priority=1)
        with Captured() as c:
            self.assertEqual(kafka_bridge.publish_ready_for_ocr(), 2)
            self.assertEqual(kafka_bridge.publish_ready_for_ocr(), 0)        # already sent
        self.assertEqual([key for _, key, _ in c.sent], ["low", "high"])
        self.assertEqual(c.sent[0][2]["intake_folder_id"], low.id)
        self.assertEqual(set(IntakeFolder.objects.values_list("sent_to", flat=True)), {"anpr.ocr"})

    @KAFKA_OCR
    def test_retry_sends_the_folder_to_the_ocr_topic_again(self):
        folder = make_folder("again", images=2)
        with Captured() as c:
            kafka_bridge.publish_ready_for_ocr()                              # first time through
            IntakeImage.objects.filter(folder=folder).update(stage="read")
            one = IntakeImage.objects.filter(folder=folder).first()
            IntakeImage.objects.filter(pk=one.pk).update(stage="failed", failed_in="ocr")
            IntakeFolder.objects.filter(pk=folder.pk).update(stage="manual")
            self.assertEqual(stage_queue.retry("image"), {"moved": 1, "folders_reopened": 1})
        self.assertEqual([key for _, key, _ in c.sent], ["again", "again"])   # sent a second time
        self.assertEqual(IntakeImage.objects.get(pk=one.pk).stage, "cleaned")

    @KAFKA_OCR
    def test_a_folder_waits_until_preprocessing_is_done(self):
        folder = make_folder(stage="new")
        with Captured() as c:
            self.assertEqual(kafka_bridge.publish_ready_for_ocr(), 0)        # still being preprocessed
            IntakeImage.objects.filter(folder=folder).update(stage="cleaned")
            self.assertEqual(kafka_bridge.publish_ready_for_ocr(), 1)        # now ready
        self.assertEqual(len(c.sent), 1)

    @patch.dict(os.environ, {"ANPR_OCR_MODE": "postgres"})        # whatever the local .env says
    def test_nothing_is_published_when_ocr_uses_postgres(self):
        make_folder()
        with Captured() as c:
            self.assertEqual(kafka_bridge.publish_ready_for_ocr(), 0)
        self.assertEqual(c.sent, [])


class FakeMessage:
    def __init__(self, data, partition=1, offset=5):
        self._v = data if isinstance(data, bytes) else json.dumps(data).encode()
        self._p, self._o = partition, offset
    def value(self): return self._v
    def key(self): return b"car"
    def partition(self): return self._p
    def offset(self): return self._o
    def topic(self): return "anpr.ocr"
    def error(self): return None


class KafkaOcrBotTests(TestCase):
    def setUp(self):
        from bots.kafka_stage import KafkaStageBot
        self.bot = KafkaStageBot("ocr-kafka-test", "ocr")
        self.bot.scfg = {**self.bot.scfg, "placeholder_seconds": 0, "max_attempts": 3}
        self.bot.pipe = {**self.bot.pipe, "use_prefect": False}     # run handlers directly, no Prefect server
        self.bot.ctx.api_cfg = {**self.bot.ctx.api_cfg, "mock": True, "mock_latency_seconds": 0}   # fake OCR API
        self.bot.bot_id = Bot.objects.create(name="ocr-kafka-test", stage="ocr").id

    def handle(self, data):
        with Captured() as c, patch("bots.kafka_stage.time.sleep"):
            self.bot.handle(FakeMessage(data), producer=None, batch_no=1)
        return c.sent

    def test_a_folder_message_reads_every_image_and_routes_the_folder(self):
        folder = make_folder(images=3)
        self.handle({"intake_folder_id": folder.id, "folder_id": "car"})
        self.assertEqual(set(IntakeImage.objects.values_list("stage", flat=True)), {"read"})
        self.assertNotEqual(IntakeFolder.objects.get().stage, "reading")

    def test_a_redelivered_message_changes_nothing(self):
        folder = make_folder(images=2)
        self.handle({"intake_folder_id": folder.id})
        routed = IntakeFolder.objects.get().stage
        self.handle({"intake_folder_id": folder.id})                          # Kafka sent it again
        self.assertEqual(IntakeFolder.objects.get().stage, routed)
        self.assertEqual(Bot.objects.get(pk=self.bot.bot_id).processed, 2)    # 2 images, read once

    def test_a_restarted_bot_gives_back_what_its_previous_run_held(self):
        # After `make restart` a bot comes back under the same name within seconds, so its old images
        # look held by a live bot. It must free them at start, or the group waits 10 minutes for them.
        folder = make_folder(images=2, stage="ocr_running")
        IntakeImage.objects.update(taken_by=self.bot.name, taken_at=timezone.now(), attempts=1)
        self.bot.should_stop = lambda: True                                   # start, then stop at once
        with patch("bots.kafka_stage.kc"), patch.object(self.bot, "register"), patch.object(self.bot, "shutdown"):
            self.bot.run()
        self.assertEqual(set(IntakeImage.objects.values_list("stage", "taken_by")), {("cleaned", "")})
        self.handle({"intake_folder_id": folder.id})                          # any bot can read them now
        self.assertEqual(set(IntakeImage.objects.values_list("stage", flat=True)), {"read"})

    def test_images_a_dead_bot_was_holding_are_finished(self):
        folder = make_folder(images=2, stage="ocr_running")
        IntakeImage.objects.update(taken_by="ocr-dead")
        self.handle({"intake_folder_id": folder.id})
        self.assertEqual(set(IntakeImage.objects.values_list("stage", flat=True)), {"read"})

    def test_images_a_live_bot_is_holding_are_left_alone(self):
        folder = make_folder(images=2, stage="ocr_running")
        Bot.objects.create(name="ocr-live", stage="ocr", last_heartbeat=timezone.now())
        IntakeImage.objects.update(taken_by="ocr-live", taken_at=timezone.now())
        self.assertEqual(stage_queue.take_folder_images("ocr", self.bot.name, folder.id, 10), [])
        self.assertTrue(stage_queue.folder_images_held("ocr", folder.id))
        self.assertEqual(set(IntakeImage.objects.values_list("taken_by", flat=True)), {"ocr-live"})

    def test_a_failing_image_is_retried_then_failed_and_the_folder_still_routed(self):
        folder = make_folder(images=3)
        calls = []
        real = self.bot.handler

        def flaky(item, cfg, ctx):
            calls.append(item["file_name"])
            if item["file_name"] == "cam_1.jpg":
                raise RuntimeError("OCR API timeout")
            return real(item, cfg, ctx)
        self.bot.handler = flaky
        self.handle({"intake_folder_id": folder.id})
        self.assertEqual(calls.count("cam_1.jpg"), 3)                          # tried max_attempts times
        stages = dict(IntakeImage.objects.values_list("file_name", "stage"))
        self.assertEqual(stages, {"cam_0.jpg": "read", "cam_1.jpg": "failed", "cam_2.jpg": "read"})
        self.assertNotEqual(IntakeFolder.objects.get().stage, "reading")

    def test_bad_messages_go_to_the_failed_topic(self):
        for bad in (b"not json", {"folder_id": "car"}, {"intake_folder_id": 999999}):
            with self.subTest(bad=bad):
                sent = self.handle(bad)
                self.assertEqual(sent[0][0], "anpr.failed")