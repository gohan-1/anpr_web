"""
LLM in Kafka mode: the request we send, the bot that reads the answers, and the mock LLM service.
No Kafka server needed: sends are captured, messages are fakes.
Run: python manage.py test core.test_kafka_llm
"""
import json
import os
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from core import housekeeping, kafka_bridge, stage_queue
from core.models import Bot, IntakeFolder, IntakeImage, LlmCall
from core.test_kafka_ocr import Captured, FakeMessage, make_folder
from services.llm_mock.__main__ import answer as mock_answer

KAFKA_LLM = patch.dict(os.environ, {"ANPR_LLM_MODE": "kafka", "ANPR_OCR_MODE": "postgres"})


def waiting_folder(name="car", confidence=0.7):
    """A folder OCR has read and sent to the LLM line."""
    folder = make_folder(name, images=2, stage="read")
    IntakeImage.objects.filter(folder=folder).update(plate_number="AB12", plate_code="A", plate_city="DXB", confidence=confidence)
    IntakeFolder.objects.filter(pk=folder.pk).update(stage="needs_llm", plate_number="AB12", plate_code="A",
                                                     plate_city="DXB", confidence=confidence)
    return IntakeFolder.objects.get(pk=folder.pk)


@KAFKA_LLM
class RequestTests(TestCase):
    def test_a_waiting_folder_is_asked_once_and_then_waits_for_the_answer(self):
        folder = waiting_folder()
        with Captured() as c:
            self.assertEqual(kafka_bridge.publish_ready_for_llm(), 1)
            self.assertEqual(kafka_bridge.publish_ready_for_llm(), 0)             # already asked
        (topic, key, data), = c.sent
        self.assertEqual((topic, key, data["request_id"], data["intake_folder_id"], data["attempt"]),
                         ("anpr.llm.requests", "car", f"{folder.id}-1", folder.id, 1))
        self.assertEqual(data["ocr"], {"plate_number": "AB12", "plate_code": "A", "plate_city": "DXB", "confidence": 0.7})
        self.assertEqual([i["file_name"] for i in data["images"]], ["cam_0.jpg", "cam_1.jpg"])
        folder.refresh_from_db()
        self.assertEqual((folder.stage, folder.taken_by, folder.attempts, folder.llm_request_id),
                         ("llm_running", "llm-service", 1, f"{folder.id}-1"))
        call = LlmCall.objects.get()
        self.assertEqual((call.request_id, call.attempt, call.answered_at, call.ok), (f"{folder.id}-1", 1, None, False))

    def test_nothing_is_sent_in_postgres_mode_or_when_the_llm_is_switched_off(self):
        waiting_folder()
        with Captured() as c:
            with patch.dict(os.environ, {"ANPR_LLM_MODE": "postgres"}):
                self.assertEqual(kafka_bridge.publish_ready_for_llm(), 0)
            stage_queue.set_enabled("llm", False)                                 # the folder goes to manual
            self.assertEqual(kafka_bridge.publish_ready_for_llm(), 0)
        self.assertEqual(c.sent, [])
        self.assertEqual(IntakeFolder.objects.get().stage, "manual")

    def test_kafka_down_leaves_the_folder_waiting(self):
        folder = waiting_folder()
        with Captured(), patch("pipeline.kafka_client.flush", side_effect=RuntimeError("Kafka is down")):
            self.assertEqual(kafka_bridge.publish_llm_safely(), 0)                # logged, not raised
        folder.refresh_from_db()
        self.assertEqual((folder.stage, folder.taken_by, folder.attempts, folder.llm_request_id), ("needs_llm", "", 0, ""))
        self.assertEqual(LlmCall.objects.count(), 0)

    def test_the_ocr_bot_asks_as_soon_as_it_routes_a_folder_to_the_llm(self):
        from core.ocr_results import finish_folder
        folder = make_folder("fresh", images=1, stage="read")
        IntakeImage.objects.filter(folder=folder).update(plate_number="AB12", confidence=0.8)   # 0.8: unclear
        with Captured() as c:
            finish_folder(folder, {})
        self.assertEqual([(t, k) for t, k, _ in c.sent], [("anpr.llm.requests", "fresh")])
        self.assertEqual(IntakeFolder.objects.get().stage, "llm_running")

    def test_no_answer_means_asked_again_by_the_housekeeping_then_failed(self):
        folder = waiting_folder()
        with Captured() as c:
            kafka_bridge.publish_ready_for_llm()
            IntakeFolder.objects.update(taken_at=timezone.now() - timedelta(minutes=20))   # no answer for 20 minutes
            self.assertEqual(housekeeping.return_stuck_items(), {"llm": 1})
            self.assertEqual(housekeeping.ask_llm(), 1)                           # asked a second time
            self.assertEqual([d["request_id"] for _, _, d in c.sent], [f"{folder.id}-1", f"{folder.id}-2"])
            IntakeFolder.objects.update(taken_at=timezone.now() - timedelta(minutes=20))
            housekeeping.return_stuck_items()                                     # max_attempts is 2: given up
        folder.refresh_from_db()
        self.assertEqual((folder.stage, folder.failed_in), ("failed", "llm"))
        with Captured() as c:                                                     # Retry: asked again, a new request id
            stage_queue.retry("folder")
            self.assertEqual(housekeeping.ask_llm(), 1)
        self.assertEqual(c.sent[0][2]["request_id"], f"{folder.id}-3")


@KAFKA_LLM
class LlmBotTests(TestCase):
    def setUp(self):
        from bots.kafka_llm import KafkaLlmBot
        mode = patch.dict(os.environ, {"ANPR_LLM_MODE": "kafka"})      # the class decorator does not cover setUp
        mode.start()
        self.addCleanup(mode.stop)
        self.bot = KafkaLlmBot("llm-kafka-test")
        self.bot.bot_id = Bot.objects.create(name="llm-kafka-test", stage="llm").id
        self.folder = waiting_folder()
        with Captured() as c:
            kafka_bridge.publish_ready_for_llm()
        self.request = c.sent[0][2]

    def answer(self, **changes):
        data = {**mock_answer(self.request), **changes}
        with Captured() as c:
            result = self.bot.handle(FakeMessage(data), producer=None)
        self.folder.refresh_from_db()
        return result, c.sent

    def test_a_confident_answer_goes_to_trip_creation(self):
        result, _ = self.answer(plate_number="XY99", confidence=0.93)
        f = self.folder
        self.assertEqual((result, f.stage, f.taken_by, f.attempts), ("needs_trip", "needs_trip", "", 0))
        self.assertEqual((f.llm_plate_number, f.llm_confidence, f.plate_number), ("XY99", 0.93, "AB12"))   # OCR's reading is kept
        self.assertEqual(f.route_reason, "LLM read XY99 with confidence 0.93")
        self.assertIsNotNone(f.llm_answered_at)
        call = LlmCall.objects.get()
        self.assertEqual((call.ok, call.plate_number, call.confidence, call.model, call.bot),
                         (True, "XY99", 0.93, "mock", "llm-kafka-test"))
        self.assertEqual(Bot.objects.get(pk=self.bot.bot_id).processed, 1)

    def test_an_unsure_answer_or_no_plate_goes_to_manual_correction(self):
        result, _ = self.answer(confidence=0.5)
        self.assertEqual((result, self.folder.stage, self.folder.route_reason),
                         ("manual", "manual", "LLM not sure: confidence 0.50 is under 0.85"))
        self.assertIsNotNone(self.folder.finished_at)

    def test_no_plate_goes_to_manual_correction(self):
        result, _ = self.answer(plate_number="", confidence=0.99)
        self.assertEqual((result, self.folder.route_reason), ("manual", "LLM found no plate"))

    def test_the_confidence_limit_comes_from_the_stage_settings(self):
        self.bot.scfg = {**self.bot.scfg, "trip_if_confidence_at_least": 0.4}
        self.assertEqual(self.answer(confidence=0.5)[0], "needs_trip")

    def test_a_failed_answer_is_asked_again_then_the_folder_fails(self):
        result, sent = self.answer(ok=False, error="model overloaded")
        self.assertEqual((result, self.folder.stage, self.folder.llm_request_id),
                         ("asked_again", "llm_running", f"{self.folder.id}-2"))
        self.assertEqual(sent[0][2]["request_id"], f"{self.folder.id}-2")
        self.request = sent[0][2]
        result, sent = self.answer(ok=False, error="model overloaded")           # max_attempts is 2
        self.assertEqual((result, self.folder.stage, self.folder.failed_in, self.folder.last_error),
                         ("failed", "failed", "llm", "model overloaded"))
        self.assertEqual(sent, [])
        self.assertEqual(list(LlmCall.objects.order_by("attempt").values_list("ok", "error")),
                         [(False, "model overloaded"), (False, "model overloaded")])

    def test_a_repeated_late_or_unknown_answer_changes_nothing(self):
        self.assertEqual(self.answer(confidence=0.93)[0], "needs_trip")
        self.assertEqual(self.answer(confidence=0.1)[0], "ignored")               # the same answer again
        self.assertEqual((self.folder.stage, self.folder.llm_confidence), ("needs_trip", 0.93))
        other = waiting_folder("other")
        with Captured():
            kafka_bridge.publish_ready_for_llm()
        self.assertEqual(self.answer(request_id=f"{other.id}-9", intake_folder_id=other.id)[0], "ignored")   # not the request it waits for
        self.assertEqual(IntakeFolder.objects.get(pk=other.pk).stage, "llm_running")

    def test_an_answer_after_the_folder_went_to_manual_is_ignored(self):
        IntakeFolder.objects.filter(pk=self.folder.pk).update(stage="manual", taken_by="")
        self.assertEqual(self.answer(confidence=0.99)[0], "ignored")
        self.assertEqual(self.folder.stage, "manual")
        self.assertTrue(LlmCall.objects.get().ok)                                 # the answer itself is still kept

    def test_bad_messages_go_to_the_failed_topic(self):
        for bad in (b"not json", {"request_id": "1-1"}, {"request_id": "1-1", "intake_folder_id": 999999}):
            with self.subTest(bad=bad):
                with Captured() as c:
                    self.assertEqual(self.bot.handle(FakeMessage(bad), producer=None), "bad")
                self.assertEqual(c.sent[0][0], "anpr.failed")


class MockServiceTests(TestCase):
    REQUEST = {"request_id": "4-1", "intake_folder_id": 4, "ocr": {"plate_number": "AB12", "confidence": 0.6},
               "images": [{"plate_number": "AB12", "confidence": 0.6}, {"plate_number": "ZZ77", "plate_city": "DXB", "confidence": 0.8}]}

    def test_it_answers_with_the_best_reading_and_a_fixed_confidence(self):
        a = mock_answer(self.REQUEST)
        self.assertEqual((a["request_id"], a["intake_folder_id"], a["ok"], a["plate_number"], a["plate_city"], a["confidence"]),
                         ("4-1", 4, True, "ZZ77", "DXB", 0.95))
        self.assertEqual(mock_answer({**self.REQUEST, "intake_folder_id": 5})["confidence"], 0.50)   # every fifth: unsure
        self.assertEqual(mock_answer({"request_id": "4-1", "intake_folder_id": 4})["plate_number"], "")
        json.dumps(a)                                                             # it must fit in a message

    def test_it_can_pretend_to_fail(self):
        a = mock_answer(self.REQUEST, fail_rate=1.0)
        self.assertEqual((a["ok"], a["plate_number"]), (False, ""))
