"""Manual review rows and their Kafka messages (core/manual_entries.py). No real Kafka needed."""
import os
from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from core import manual_entries
from core.models import IntakeFolder, ManualEntry

from .test_kafka_ocr import Captured, make_folder

KAFKA_MANUAL = patch.dict(os.environ, {"ANPR_MANUAL_MODE": "kafka"})


def in_manual(name="car", **fields):
    folder = make_folder(name, images=2, stage="read")
    values = {"stage": "manual", "route_reason": "Best read AB12 has plate confidence 0.50, between 0.4 and 0.79",
              "plate_number": "AB12", "plate_code": "L", "plate_city": "Dubai", "confidence": 0.5, **fields}
    IntakeFolder.objects.filter(pk=folder.pk).update(**values)
    return IntakeFolder.objects.get(pk=folder.pk)


class OpenMissingTests(TestCase):
    def test_a_folder_in_manual_gets_one_row_with_what_ocr_read(self):
        folder = in_manual()
        self.assertEqual(manual_entries.open_missing(), 1)
        row = ManualEntry.objects.get()
        self.assertEqual((row.folder_id, row.action, row.entered_at, row.sent_at), (folder.id, "", None, None))
        self.assertEqual((row.ocr_plate_number, row.ocr_plate_code, row.ocr_plate_city, row.ocr_confidence),
                         ("AB12", "L", "Dubai", 0.5))
        self.assertEqual((row.llm_plate_number, row.llm_confidence), ("", None))
        self.assertIn("between 0.4 and 0.79", row.came_from)

    def test_calling_it_again_creates_nothing(self):
        in_manual()
        manual_entries.open_missing()
        self.assertEqual(manual_entries.open_missing(), 0)
        self.assertEqual(ManualEntry.objects.count(), 1)

    def test_the_llm_answer_is_copied_too(self):
        in_manual(llm_plate_number="AB13", llm_plate_code="M", llm_plate_city="Sharjah", llm_confidence=0.6,
                  llm_answered_at=timezone.now(), route_reason="LLM not sure: confidence 0.60 is under 0.85")
        manual_entries.open_missing()
        row = ManualEntry.objects.get()
        self.assertEqual((row.llm_plate_number, row.llm_plate_code, row.llm_plate_city, row.llm_confidence),
                         ("AB13", "M", "Sharjah", 0.6))
        self.assertEqual(row.came_from, "LLM not sure: confidence 0.60 is under 0.85")

    def test_only_folders_in_manual_and_only_the_ones_asked_for(self):
        a, b = in_manual("a"), in_manual("b")
        in_manual("elsewhere", stage="needs_trip")
        self.assertEqual(manual_entries.open_missing([a.id]), 1)
        self.assertEqual(list(ManualEntry.objects.values_list("folder_id", flat=True)), [a.id])
        self.assertEqual(manual_entries.open_missing(), 1)                     # now b; never "elsewhere"
        self.assertEqual(set(ManualEntry.objects.values_list("folder_id", flat=True)), {a.id, b.id})

    def test_a_folder_that_comes_back_to_manual_gets_a_second_row(self):
        folder = in_manual()
        manual_entries.open_missing()
        ManualEntry.objects.update(action="correct", plate_number="AB99", entered_at=timezone.now())   # a person decided
        self.assertEqual(manual_entries.open_missing(), 1)                     # it is still (or again) in manual
        self.assertEqual(ManualEntry.objects.filter(folder=folder).count(), 2)

    def test_the_database_refuses_a_second_open_row(self):
        folder = in_manual()
        manual_entries.open_missing()
        with self.assertRaises(IntegrityError), transaction.atomic():
            ManualEntry.objects.create(folder=folder)


class PublishUnsentTests(TestCase):
    @KAFKA_MANUAL
    def test_unsent_rows_are_sent_once_and_marked(self):
        folder = in_manual()
        manual_entries.open_missing()
        with Captured() as c:
            self.assertEqual(manual_entries.publish_unsent(), 1)
            self.assertEqual(manual_entries.publish_unsent(), 0)               # already sent
        (topic, key, data), = c.sent
        row = ManualEntry.objects.get()
        self.assertEqual((topic, key), (manual_entries.manual_topic(), "car"))
        self.assertEqual((data["manual_entry_id"], data["intake_folder_id"], data["folder_id"]),
                         (row.id, folder.id, "car"))
        self.assertEqual(data["ocr"], {"plate_number": "AB12", "plate_code": "L", "plate_city": "Dubai", "confidence": 0.5})
        self.assertIsNone(data["llm"])                                         # this folder never saw the LLM
        self.assertEqual(data["latest"]["source"], "ocr")
        self.assertEqual(len(data["images"]), 2)
        self.assertEqual(row.sent_to, topic)
        self.assertIsNotNone(row.sent_at)

    @KAFKA_MANUAL
    def test_the_latest_reading_is_the_llm_one_when_the_llm_answered(self):
        in_manual(llm_plate_number="AB13", llm_confidence=0.6, llm_answered_at=timezone.now())
        manual_entries.open_missing()
        with Captured() as c:
            manual_entries.publish_unsent()
        data = c.sent[0][2]
        self.assertEqual((data["latest"]["source"], data["latest"]["plate_number"], data["latest"]["confidence"]),
                         ("llm", "AB13", 0.6))
        self.assertEqual(data["llm"]["plate_number"], "AB13")

    def test_nothing_is_sent_when_manual_is_not_in_kafka_mode(self):
        in_manual()
        manual_entries.open_missing()
        with Captured() as c:
            self.assertEqual(manual_entries.publish_unsent(), 0)
        self.assertEqual(c.sent, [])
        self.assertIsNone(ManualEntry.objects.get().sent_at)

    @KAFKA_MANUAL
    def test_kafka_down_leaves_the_row_unsent_and_the_next_call_sends_it(self):
        in_manual()
        with Captured() as c, patch("pipeline.kafka_client.flush", side_effect=RuntimeError("Kafka is down")):
            self.assertEqual(manual_entries.open_and_publish_safely(), (1, 0))     # row saved, never raises
        self.assertIsNone(ManualEntry.objects.get().sent_at)
        with Captured() as c:
            self.assertEqual(manual_entries.open_and_publish_safely(), (0, 1))     # e.g. the housekeeper, later
        self.assertEqual(len(c.sent), 1)
        self.assertIsNotNone(ManualEntry.objects.get().sent_at)


@KAFKA_MANUAL
class WiringTests(TestCase):
    """The three places that call it: the OCR bot, the LLM bot and the housekeeper."""
    def setUp(self):
        mode = patch.dict(os.environ, {"ANPR_MANUAL_MODE": "kafka"})      # the class decorator does not cover setUp
        mode.start()
        self.addCleanup(mode.stop)

    def read_folder(self, confidence):
        folder = make_folder(images=2, stage="read")
        folder.images.update(plate_number="AB12", confidence=confidence)
        return folder

    def test_ocr_sending_a_folder_to_manual_opens_its_row_and_announces_it(self):
        from core.ocr_results import finish_folder
        folder = self.read_folder(0.5)                                         # between the manual and the LLM limit
        with Captured() as c:
            finish_folder(folder, {})
        row = ManualEntry.objects.get()
        self.assertEqual((row.folder_id, row.ocr_plate_number, row.ocr_confidence), (folder.id, "AB12", 0.5))
        self.assertIsNotNone(row.sent_at)
        self.assertEqual([(t, d["manual_entry_id"]) for t, _, d in c.sent], [(manual_entries.manual_topic(), row.id)])

    def test_ocr_sending_a_folder_elsewhere_opens_nothing(self):
        from core.ocr_results import finish_folder
        for confidence in (0.99, 0.1):                                         # trip, discard
            with self.subTest(confidence=confidence), Captured() as c:
                finish_folder(self.read_folder(confidence), {})
                self.assertEqual((ManualEntry.objects.count(), c.sent), (0, []))
                IntakeFolder.objects.all().delete()

    def test_llm_switched_off_the_unclear_folder_gets_its_row(self):
        from core import stage_queue
        from core.ocr_results import finish_folder
        stage_queue.set_enabled("llm", False)
        with Captured():
            finish_folder(self.read_folder(0.85), {})                          # would have gone to the LLM
        self.assertTrue(ManualEntry.objects.get().came_from.startswith("LLM is switched off"))

    def test_an_unsure_llm_answer_opens_a_row_with_both_readings(self):
        from bots.kafka_llm import KafkaLlmBot
        from core import kafka_bridge
        from core.models import Bot
        from core.test_kafka_llm import waiting_folder
        from core.test_kafka_ocr import FakeMessage
        from services.llm_mock.__main__ import answer as mock_answer
        with patch.dict(os.environ, {"ANPR_LLM_MODE": "kafka"}):
            bot = KafkaLlmBot("llm-kafka-test")
            bot.bot_id = Bot.objects.create(name="llm-kafka-test", stage="llm").id
            folder = waiting_folder(confidence=0.8)
            with Captured() as c:
                kafka_bridge.publish_ready_for_llm()
            request = c.sent[0][2]
            with Captured() as c:
                bot.handle(FakeMessage({**mock_answer(request), "plate_number": "AB13", "confidence": 0.5}), producer=None)
        row = ManualEntry.objects.get()
        self.assertEqual((row.folder_id, row.ocr_plate_number, row.ocr_confidence, row.llm_plate_number, row.llm_confidence),
                         (folder.id, "AB12", 0.8, "AB13", 0.5))
        self.assertEqual(row.came_from, "LLM not sure: confidence 0.50 is under 0.85")
        (_, _, data), = c.sent
        self.assertEqual((data["latest"]["source"], data["latest"]["plate_number"]), ("llm", "AB13"))

    def test_a_confident_llm_answer_opens_nothing(self):
        from bots.kafka_llm import KafkaLlmBot
        from core import kafka_bridge
        from core.models import Bot
        from core.test_kafka_llm import waiting_folder
        from core.test_kafka_ocr import FakeMessage
        from services.llm_mock.__main__ import answer as mock_answer
        with patch.dict(os.environ, {"ANPR_LLM_MODE": "kafka"}):
            bot = KafkaLlmBot("llm-kafka-test")
            bot.bot_id = Bot.objects.create(name="llm-kafka-test", stage="llm").id
            waiting_folder()
            with Captured() as c:
                kafka_bridge.publish_ready_for_llm()
            request = c.sent[0][2]
            with Captured() as c:
                bot.handle(FakeMessage({**mock_answer(request), "confidence": 0.99}), producer=None)
        self.assertEqual((ManualEntry.objects.count(), c.sent), (0, []))

    def test_the_housekeeper_catches_folders_already_in_manual(self):
        from io import StringIO

        from django.core.management import call_command
        in_manual("old-1")
        in_manual("old-2")
        out = StringIO()
        with Captured() as c:
            call_command("housekeeper", "--once", stdout=out)
            call_command("housekeeper", "--once", stdout=out)                  # the second round finds nothing new
        self.assertEqual((ManualEntry.objects.count(), len(c.sent)), (2, 2))
        self.assertEqual(out.getvalue().count("Manual review: 2 new row(s), 2 message(s) sent"), 1)

    def test_the_housekeeper_catches_folders_moved_when_the_llm_is_switched_off(self):
        from core import housekeeping, stage_queue
        from core.test_kafka_llm import waiting_folder
        waiting_folder()                                                       # waits for the LLM
        stage_queue.set_enabled("llm", False)                                  # moves it to manual at once
        self.assertEqual(IntakeFolder.objects.get().stage, "manual")
        with Captured() as c:
            self.assertEqual(housekeeping.open_manual_entries(), (1, 1))
        self.assertEqual(len(c.sent), 1)
