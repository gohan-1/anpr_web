"""Trip rows and their Kafka messages (core/trips.py). No real Kafka needed."""
import os
from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from core import trips
from core.models import IntakeFolder, ManualEntry, Trip

from .test_kafka_ocr import Captured, make_folder

PUBLISH = patch.dict(os.environ, {"ANPR_TRIP_PUBLISH": "1"})


def at_trip(name="car", **fields):
    folder = make_folder(name, images=2, stage="read")
    values = {"stage": "needs_trip", "accuracy": "high", "route_reason": "AB12 read with plate confidence 0.99 (at least 0.95)",
              "plate_number": "AB12", "plate_code": "L", "plate_city": "Dubai", "confidence": 0.99, **fields}
    IntakeFolder.objects.filter(pk=folder.pk).update(**values)
    return IntakeFolder.objects.get(pk=folder.pk)


class OpenMissingTests(TestCase):
    def test_a_folder_at_trip_creation_gets_one_row_with_the_ocr_plate_and_its_accuracy(self):
        folder = at_trip(accuracy="low")
        self.assertEqual(trips.open_missing(), 1)
        self.assertEqual(trips.open_missing(), 0)                              # never a second row
        t = Trip.objects.get()
        self.assertEqual((t.folder_id, t.accuracy, t.plate_number, t.plate_code, t.plate_city, t.confidence, t.plate_source),
                         (folder.id, "low", "AB12", "L", "Dubai", 0.99, "ocr"))
        self.assertIn("at least 0.95", t.came_from)
        self.assertIsNone(t.sent_at)

    def test_the_llm_plate_wins_over_ocr(self):
        at_trip(llm_plate_number="AB13", llm_plate_code="M", llm_plate_city="Sharjah", llm_confidence=0.93,
                llm_answered_at=timezone.now(), confidence=0.8)
        trips.open_missing()
        t = Trip.objects.get()
        self.assertEqual((t.plate_number, t.plate_code, t.plate_city, t.confidence, t.plate_source),
                         ("AB13", "M", "Sharjah", 0.93, "llm"))

    def test_a_persons_decision_wins_over_both(self):
        folder = at_trip(llm_plate_number="AB13", llm_confidence=0.93, llm_answered_at=timezone.now())
        ManualEntry.objects.create(folder=folder, action="correct", plate_number="AB99", plate_code="K",
                                   plate_city="Ajman", entered_by="sam", entered_at=timezone.now())
        trips.open_missing()
        t = Trip.objects.get()
        self.assertEqual((t.plate_number, t.plate_code, t.plate_city, t.confidence, t.plate_source),
                         ("AB99", "K", "Ajman", None, "manual"))

    def test_folders_the_trip_bot_already_moved_on_are_found_too_others_are_not(self):
        a, b, c = at_trip("a"), at_trip("b", stage="trip_running"), at_trip("c", stage="done")
        at_trip("d", stage="manual")
        at_trip("e", stage="needs_llm")
        self.assertEqual(trips.open_missing(), 3)
        self.assertEqual(set(Trip.objects.values_list("folder_id", flat=True)), {a.id, b.id, c.id})

    def test_only_the_folders_asked_for(self):
        a = at_trip("a")
        at_trip("b")
        self.assertEqual(trips.open_missing([a.id]), 1)
        self.assertEqual(list(Trip.objects.values_list("folder_id", flat=True)), [a.id])

    def test_the_database_refuses_a_second_row_for_a_folder(self):
        folder = at_trip()
        trips.open_missing()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Trip.objects.create(folder=folder, accuracy="high", plate_source="ocr")


class PublishUnsentTests(TestCase):
    @PUBLISH
    def test_unsent_rows_are_sent_once_and_marked(self):
        folder = at_trip(accuracy="low")
        trips.open_missing()
        with Captured() as c:
            self.assertEqual(trips.publish_unsent(), 1)
            self.assertEqual(trips.publish_unsent(), 0)                        # already sent
        (topic, key, data), = c.sent
        t = Trip.objects.get()
        self.assertEqual((topic, key), (trips.trip_topic(), "car"))
        self.assertEqual((data["trip_id"], data["intake_folder_id"], data["folder_id"], data["accuracy"]),
                         (t.id, folder.id, "car", "low"))
        self.assertEqual(data["plate"], {"plate_number": "AB12", "plate_code": "L", "plate_city": "Dubai",
                                         "confidence": 0.99, "source": "ocr"})
        self.assertEqual(t.sent_to, topic)
        self.assertIsNotNone(t.sent_at)

    def test_nothing_is_sent_when_publishing_is_off(self):
        at_trip()
        trips.open_missing()
        with Captured() as c:
            self.assertEqual(trips.publish_unsent(), 0)
        self.assertEqual(c.sent, [])
        self.assertIsNone(Trip.objects.get().sent_at)

    @PUBLISH
    def test_kafka_down_leaves_the_row_unsent_and_the_next_call_sends_it(self):
        at_trip()
        with Captured(), patch("pipeline.kafka_client.flush", side_effect=RuntimeError("Kafka is down")):
            self.assertEqual(trips.open_and_publish_safely(), (1, 0))          # row saved, never raises
        self.assertIsNone(Trip.objects.get().sent_at)
        with Captured() as c:
            self.assertEqual(trips.open_and_publish_safely(), (0, 1))          # e.g. the housekeeper, later
        self.assertEqual(len(c.sent), 1)
        self.assertIsNotNone(Trip.objects.get().sent_at)


@PUBLISH
class WiringTests(TestCase):
    """The three places that call it: the OCR bot, the LLM bot and the housekeeper."""
    def setUp(self):
        mode = patch.dict(os.environ, {"ANPR_TRIP_PUBLISH": "1"})          # the class decorator does not cover setUp
        mode.start()
        self.addCleanup(mode.stop)

    def read_folder(self, confidence):
        folder = make_folder(images=2, stage="read")
        folder.images.update(plate_number="AB12", confidence=confidence)
        return folder

    def test_ocr_sending_a_sure_folder_to_trip_opens_its_row_and_announces_it(self):
        from core.ocr_results import finish_folder
        folder = self.read_folder(0.99)
        with Captured() as c:
            finish_folder(folder, {})
        t = Trip.objects.get()
        self.assertEqual((t.folder_id, t.plate_number, t.confidence, t.plate_source, t.accuracy),
                         (folder.id, "AB12", 0.99, "ocr", "low"))
        self.assertIsNotNone(t.sent_at)
        self.assertEqual([(topic, d["trip_id"]) for topic, _, d in c.sent], [(trips.trip_topic(), t.id)])

    def test_ocr_sending_a_folder_elsewhere_opens_no_trip(self):
        from core.ocr_results import finish_folder
        for confidence in (0.85, 0.5, 0.1):                                    # LLM, manual, discard
            with self.subTest(confidence=confidence), Captured():
                finish_folder(self.read_folder(confidence), {})
                self.assertEqual(Trip.objects.count(), 0)
                IntakeFolder.objects.all().delete()

    def llm_answer(self, **changes):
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
                bot.handle(FakeMessage({**mock_answer(request), **changes}), producer=None)
        return folder, c.sent

    def test_a_confident_llm_answer_opens_the_trip_with_the_llm_plate(self):
        folder, sent = self.llm_answer(plate_number="AB13", confidence=0.93)
        t = Trip.objects.get()
        self.assertEqual((t.folder_id, t.plate_number, t.confidence, t.plate_source), (folder.id, "AB13", 0.93, "llm"))
        self.assertEqual(t.came_from, "LLM read AB13 with confidence 0.93")
        (_, _, data), = sent
        self.assertEqual((data["plate"]["source"], data["plate"]["plate_number"]), ("llm", "AB13"))

    def test_an_unsure_llm_answer_opens_no_trip(self):
        self.llm_answer(confidence=0.5)
        self.assertEqual((Trip.objects.count(), ManualEntry.objects.count()), (0, 1))     # it went to manual instead

    def test_the_housekeeper_catches_folders_already_at_trip_creation(self):
        from io import StringIO

        from django.core.management import call_command
        at_trip("old-1", stage="done")
        at_trip("old-2")
        out = StringIO()
        with Captured() as c:
            call_command("housekeeper", "--once", stdout=out)
            call_command("housekeeper", "--once", stdout=out)                  # the second round finds nothing new
        self.assertEqual((Trip.objects.count(), len(c.sent)), (2, 2))
        self.assertEqual(out.getvalue().count("Trips: 2 new row(s), 2 message(s) sent"), 1)
