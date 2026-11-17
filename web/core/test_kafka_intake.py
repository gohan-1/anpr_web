"""
Kafka-mode reader tests. No Kafka server needed: the message handling is tested directly,
and the bot is given fake messages and a fake producer.
Run: python manage.py test core.test_kafka_intake
"""
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase

from core import stage_queue
from core.models import Bot, IntakeFolder, IntakeImage
from services.reader.kafka_intake import BadMessage, handle_message, priorities_from

EXT = {".jpg", ".png"}


class Storage:
    """A temporary image storage with vehicle folders inside."""
    def __init__(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)

    def vehicle(self, rel, contents=(b"a", b"b")):
        folder = self.root / rel
        folder.mkdir(parents=True)
        for i, data in enumerate(contents):
            (folder / f"cam_{i}.jpg").write_bytes(data)
        return folder


def handle(storage, data, wait=0.2):
    return handle_message(data, root=storage.root, extensions=EXT, priorities={"low": 1, "high": 2},
                          instance="test", first_stage=stage_queue.first_image_stage(), wait_seconds=wait)


class HandleMessageTests(TestCase):
    def setUp(self):
        self.s = Storage()

    def tearDown(self):
        self.s.dir.cleanup()

    def test_registers_a_folder_with_its_priority(self):
        self.s.vehicle("high_accuracy/car_1", contents=(b"x", b"x", b"y"))
        r = handle(self.s, {"folder_id": "car_1", "folder": "high_accuracy/car_1", "accuracy": "high"})
        self.assertEqual((r.registered, r.images), (True, 3))
        folder = IntakeFolder.objects.get()
        self.assertEqual((folder.source, folder.accuracy, folder.priority, folder.duplicate_count),
                         ("kafka", "high", 2, 1))
        self.assertEqual(sorted(IntakeImage.objects.values_list("stage", flat=True)), ["new", "new", "skipped"])

    def test_a_redelivered_message_is_registered_only_once(self):
        self.s.vehicle("low_accuracy/car_1")
        msg = {"folder_id": "car_1", "folder": "low_accuracy/car_1", "accuracy": "low"}
        self.assertTrue(handle(self.s, msg).registered)
        self.assertFalse(handle(self.s, msg).registered)          # Kafka delivered it twice: no harm
        self.assertEqual(IntakeFolder.objects.count(), 1)

    def test_only_the_listed_images_are_taken(self):
        self.s.vehicle("low_accuracy/car_1", contents=(b"a", b"b", b"c"))
        r = handle(self.s, {"folder_id": "car_1", "folder": "low_accuracy/car_1", "accuracy": "low",
                            "images": ["cam_0.jpg", "cam_2.jpg"]})
        self.assertEqual(r.images, 2)

    def test_images_arriving_a_little_late_are_waited_for(self):
        msg = {"folder_id": "car_1", "folder": "low_accuracy/car_1", "accuracy": "low"}
        import threading
        threading.Timer(0.5, lambda: self.s.vehicle("low_accuracy/car_1")).start()
        self.assertTrue(handle(self.s, msg, wait=5).registered)

    def test_preprocessing_switched_off_sends_images_straight_to_ocr(self):
        stage_queue.set_enabled("preprocess", False)
        self.s.vehicle("low_accuracy/car_1")
        handle(self.s, {"folder_id": "car_1", "folder": "low_accuracy/car_1", "accuracy": "low"})
        self.assertEqual(set(IntakeImage.objects.values_list("stage", flat=True)), {"cleaned"})

    def test_bad_messages_are_refused_with_a_reason(self):
        self.s.vehicle("low_accuracy/car_1")
        cases = {
            "not a JSON object": ["a", "list"],
            '"folder_id" is missing': {"folder": "low_accuracy/car_1", "accuracy": "low"},
            '"accuracy" must be': {"folder_id": "c", "folder": "low_accuracy/car_1", "accuracy": "medium"},
            "outside the image storage": {"folder_id": "c", "folder": "../../etc", "accuracy": "low"},
            "file names only": {"folder_id": "c", "folder": "low_accuracy/car_1", "accuracy": "low",
                                "images": ["../secret.jpg"]},
            "still not found": {"folder_id": "c", "folder": "low_accuracy/nope", "accuracy": "low"},
            "its images still not found": {"folder_id": "c", "folder": "low_accuracy/car_1", "accuracy": "low",
                                           "images": ["missing.jpg"]},
        }
        for expected, data in cases.items():
            with self.subTest(expected):
                with self.assertRaisesMessage(BadMessage, expected):
                    handle(self.s, data, wait=0.1)
        self.assertEqual(IntakeFolder.objects.count(), 0)

    def test_priorities_come_from_the_sources(self):
        self.assertEqual(priorities_from({"sources": [{"accuracy": "low", "priority": 5},
                                                      {"accuracy": "high", "priority": 9}]}), {"low": 5, "high": 9})
        self.assertEqual(priorities_from({}), {"low": 1, "high": 2})


class FakeMessage:
    def __init__(self, value, key=b"car_1", partition=3, offset=17):
        self._v, self._k, self._p, self._o = value, key, partition, offset
    def value(self): return self._v
    def key(self): return self._k
    def partition(self): return self._p
    def offset(self): return self._o
    def topic(self): return "anpr.folders"
    def error(self): return None


class KafkaReaderBotTests(TestCase):
    """The bot's handle(): success counts, and bad messages go to the failed topic."""

    def setUp(self):
        from bots.kafka_reader import KafkaReaderBot
        self.s = Storage()
        self.bot = KafkaReaderBot("reader-kafka-test")
        self.bot.root = self.s.root
        self.bot.wait_seconds = 0.1
        self.bot.bot_id = Bot.objects.create(name="reader-kafka-test", stage="reader").id
        self.sent = []

    def tearDown(self):
        self.s.dir.cleanup()

    def run_handle(self, value):
        with patch("bots.kafka_reader.kc.send", side_effect=lambda p, topic, key, data: self.sent.append((topic, data))), \
             patch("bots.kafka_reader.kc.flush"):
            self.bot.handle(FakeMessage(value), producer=None)

    def test_good_message_is_registered_and_counted(self):
        self.s.vehicle("low_accuracy/car_1")
        self.run_handle(json.dumps({"folder_id": "car_1", "folder": "low_accuracy/car_1", "accuracy": "low"}).encode())
        self.assertEqual(IntakeFolder.objects.count(), 1)
        self.assertEqual(Bot.objects.get(pk=self.bot.bot_id).processed, 1)
        self.assertEqual(self.sent, [])

    def test_unreadable_json_goes_to_the_failed_topic_with_its_position(self):
        self.run_handle(b"this is not json")
        topic, data = self.sent[0]
        self.assertEqual(topic, "anpr.failed")
        self.assertEqual((data["partition"], data["offset"], data["message"]), (3, 17, "this is not json"))
        self.assertEqual(Bot.objects.get(pk=self.bot.bot_id).failed, 1)

    def test_bad_message_goes_to_the_failed_topic_with_the_reason(self):
        self.run_handle(json.dumps({"folder_id": "car_1"}).encode())
        self.assertIn('"folder" is missing', self.sent[0][1]["reason"])
        self.assertEqual(IntakeFolder.objects.count(), 0)


class ReaderSendsToOcrTests(KafkaReaderBotTests):
    """With OCR in Kafka mode and preprocessing off, the reader passes the folder straight on."""

    def test_registered_folder_is_sent_to_the_ocr_topic(self):
        import os
        from core import kafka_bridge
        stage_queue.set_enabled("preprocess", False)
        self.s.vehicle("low_accuracy/car_1")
        kafka_bridge._producer = None
        with patch.dict(os.environ, {"ANPR_OCR_MODE": "kafka"}), \
             patch("pipeline.kafka_client.make_producer", return_value=object()):
            self.run_handle(json.dumps({"folder_id": "car_1", "folder": "low_accuracy/car_1", "accuracy": "low"}).encode())
        topics = [t for t, _ in self.sent]
        self.assertEqual(topics, ["anpr.ocr"])
        self.assertEqual(IntakeFolder.objects.get().sent_to, "anpr.ocr")