"""
Assembly-line tests: queue safety, bots, folder routing, and the Pipeline API.
Run: python manage.py test core        (uses a temporary copy of your database)
"""
import threading
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from bots.runner import StageBot
from core import stage_queue
from core.models import Bot, BotEvent, IntakeFolder, IntakeImage


def make_folder(name="car", images=3, priority=1, accuracy="low"):
    folder = IntakeFolder.objects.create(path=f"/data/{name}", name=name, source="test",
                                         accuracy=accuracy, priority=priority, image_count=images)
    IntakeImage.objects.bulk_create([
        IntakeImage(folder=folder, file_name=f"cam_{i}.jpg", path=f"/data/{name}/cam_{i}.jpg",
                    size_bytes=1, sha256=f"{name}{i}", modified_at=timezone.now(), priority=priority)
        for i in range(images)])
    return folder


def run_until_line_empty(stage):
    """Runs a real bot in this thread and stops it as soon as its line is empty."""
    bot = StageBot(f"test-{stage}", stage)
    bot.scfg = {**bot.scfg, "placeholder_seconds": 0}
    bot.ctx.api_cfg = {**bot.ctx.api_cfg, "mock": True, "mock_latency_seconds": 0}   # instant fake OCR
    bot.nap = lambda seconds: setattr(bot, "stopping", True)     # empty line -> stop instead of waiting
    bot.run()
    return Bot.objects.get(name=f"test-{stage}")


class ManyBotsTests(TransactionTestCase):
    """Real concurrency: several threads, each with its own database connection."""

    def test_eight_bots_never_take_the_same_image(self):
        for n in range(20):
            make_folder(f"car_{n}", images=20)                      # 400 images waiting
        taken, lock = [], threading.Lock()

        def bot(i):
            try:
                while items := stage_queue.take("preprocess", f"bot-{i}", 15):
                    with lock:
                        taken.extend(item.id for item in items)
            finally:
                connection.close()

        threads = [threading.Thread(target=bot, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(taken), 400)                           # every image taken...
        self.assertEqual(len(set(taken)), 400)                      # ...exactly once
        self.assertGreater(len({i.taken_by for i in IntakeImage.objects.all()}), 1)   # work was shared


class QueueTests(TestCase):
    def test_low_accuracy_comes_out_first(self):
        make_folder("high", images=2, priority=2, accuracy="high")   # arrived first
        make_folder("low", images=2, priority=1)                     # arrived later
        names = [i.folder.name for i in stage_queue.take("preprocess", "b", 2)]
        self.assertEqual(names, ["low", "low"])

    def test_failed_item_retries_then_gives_up(self):
        make_folder(images=1)
        for expected in ("new", "failed"):                            # max_attempts=2
            item = stage_queue.take("preprocess", "b", 1)[0]
            self.assertEqual(stage_queue.fail("preprocess", item, "b", "boom", max_attempts=2), expected)
        self.assertEqual(IntakeImage.objects.get().last_error, "boom")

    def test_release_gives_items_back_without_counting_a_try(self):
        make_folder(images=2)
        items = stage_queue.take("preprocess", "b", 2)
        stage_queue.release("preprocess", items, "b")
        self.assertEqual(list(IntakeImage.objects.values_list("stage", "attempts")), [("new", 0)] * 2)

    def test_stuck_items_return_and_the_old_bot_cannot_overwrite(self):
        make_folder(images=1)
        item = stage_queue.take("preprocess", "dead-bot", 1)[0]
        IntakeImage.objects.update(taken_at=timezone.now() - timedelta(minutes=30))
        self.assertEqual(stage_queue.return_stuck("preprocess", 10, 3), 1)
        again = stage_queue.take("preprocess", "new-bot", 1)[0]
        self.assertFalse(stage_queue.finish("preprocess", item, "dead-bot", "cleaned"))   # too late
        self.assertTrue(stage_queue.finish("preprocess", again, "new-bot", "cleaned"))

    def test_folder_is_routed_exactly_once(self):
        folder = make_folder(images=2)
        IntakeImage.objects.update(stage="read")
        ready = stage_queue.folders_ready([folder.id])
        self.assertEqual(len(ready), 1)
        self.assertTrue(stage_queue.route_folder(ready[0], "needs_trip", "test"))
        self.assertFalse(stage_queue.route_folder(ready[0], "needs_llm", "a second bot, too late"))
        self.assertEqual(IntakeFolder.objects.get().stage, "needs_trip")

    def test_folder_waits_until_every_image_is_finished(self):
        folder = make_folder(images=2)
        IntakeImage.objects.filter(file_name="cam_0.jpg").update(stage="read")
        self.assertEqual(stage_queue.folders_ready([folder.id]), [])


class BotRunTests(TestCase):
    def test_whole_line_from_new_images_to_done(self):
        for n in range(10):
            make_folder(f"car_{n}", images=3)
        for stage in ("preprocess", "ocr", "llm", "trip"):
            bot = run_until_line_empty(stage)
            self.assertEqual(bot.state, Bot.State.STOPPED)
        self.assertEqual(IntakeImage.objects.exclude(stage="read").count(), 0)
        stages = dict(IntakeFolder.objects.values_list("name", "stage"))
        self.assertTrue(set(stages.values()) <= {"done", "manual"})
        self.assertEqual(Bot.objects.get(name="test-preprocess").processed, 30)
        self.assertTrue(IntakeImage.objects.exclude(cleaned_path="").exists())
        # each stage counts its own tries: finished items carry no attempts into the next stage
        self.assertEqual(IntakeImage.objects.exclude(attempts=0).count(), 0)

    def test_backpressure_pauses_when_the_next_line_is_full(self):
        make_folder(images=5)
        bot = StageBot("test-bp", "preprocess")
        bot.scfg = {**bot.scfg, "pause_if_next_line_over": 0}
        IntakeImage.objects.filter(file_name="cam_0.jpg").update(stage="cleaned")   # OCR line not empty
        self.assertTrue(bot.line_too_full())


class PipelineApiTests(APITestCase):
    def setUp(self):
        get_user_model().objects.create_user("sam", password="pass12345")
        token = self.client.post("/api/auth/login/", {"username": "sam", "password": "pass12345"},
                                 format="json").data["token"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token}")

    def test_overview_lists_every_stage_in_order(self):
        make_folder(images=4)
        r = self.client.get("/api/pipeline/")
        self.assertEqual([s["stage"] for s in r.data["stages"]], ["reader", "preprocess", "ocr", "llm", "trip"])
        self.assertEqual(r.data["stages"][1]["waiting"], 4)

    def test_scale_up_and_down(self):
        r = self.client.post("/api/pipeline/ocr/scale/", {"count": 3}, format="json")
        self.assertEqual(r.status_code, 200)                     # the page uses this reply right away
        self.assertEqual({x["stage"]: x["bots_wanted"] for x in r.data["stages"]}["ocr"], 3)
        self.assertEqual(sorted(Bot.objects.filter(stage="ocr").values_list("name", flat=True)),
                         ["ocr-1", "ocr-2", "ocr-3"])
        Bot.objects.filter(name="ocr-3").update(state=Bot.State.RUNNING, pid=123)   # pretend it runs
        self.client.post("/api/pipeline/ocr/scale/", {"count": 1}, format="json")
        bots = {b.name: b for b in Bot.objects.filter(stage="ocr")}
        self.assertTrue(bots["ocr-3"].delete_requested)          # running: finishes its batch first
        self.assertNotIn("ocr-2", bots)                         # never started: removed at once
        self.assertFalse(bots["ocr-1"].delete_requested)

    def test_scale_rejects_bad_input(self):
        self.assertEqual(self.client.post("/api/pipeline/nope/scale/", {"count": 1}, format="json").status_code, 404)
        self.assertEqual(self.client.post("/api/pipeline/ocr/scale/", {"count": 999}, format="json").status_code, 400)

    def test_bots_can_be_filtered_by_stage(self):
        self.client.post("/api/pipeline/llm/scale/", {"count": 2}, format="json")
        self.client.post("/api/pipeline/trip/scale/", {"count": 1}, format="json")
        names = [b["name"] for b in self.client.get("/api/bots/?stage=llm").data["results"]]
        self.assertEqual(names, ["llm-1", "llm-2"])


class MaintenanceTests(APITestCase):
    """What the Pipeline page uses to maintain the line: settings, failed items, retry."""

    def setUp(self):
        get_user_model().objects.create_user("sam", password="pass12345")
        token = self.client.post("/api/auth/login/", {"username": "sam", "password": "pass12345"},
                                 format="json").data["token"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token}")

    def fail_all(self, stage, bot="b1"):
        """Takes every item of the stage's line and fails it for good."""
        items = stage_queue.take(stage, bot, 1000)
        for item in items:
            stage_queue.fail(stage, item, bot, "engine said no", max_attempts=1)
        return items

    def test_settings_change_is_saved_validated_and_reset(self):
        r = self.client.patch("/api/pipeline/ocr/settings/", {"batch_size": 50}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(stage_queue.settings_of("ocr")["batch_size"], 50)
        overview = {s["stage"]: s for s in self.client.get("/api/pipeline/").data["stages"]}
        self.assertEqual(overview["ocr"]["editable"]["batch_size"]["value"], 50)
        self.assertEqual(overview["ocr"]["editable"]["batch_size"]["default"], 20)
        bad = self.client.patch("/api/pipeline/ocr/settings/", {"batch_size": 0, "placeholder_seconds": 1}, format="json")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(set(bad.data), {"batch_size", "placeholder_seconds"})
        self.client.patch("/api/pipeline/ocr/settings/", {"batch_size": None}, format="json")   # back to default
        self.assertEqual(stage_queue.settings_of("ocr")["batch_size"], 20)

    def test_running_bot_picks_up_new_settings_before_its_next_batch(self):
        make_folder(images=7)
        stage_queue.save_settings("preprocess", {"batch_size": 2})
        bot = StageBot("test-live", "preprocess")
        sizes = []
        real_process = bot.process

        def watch(items, n):
            sizes.append(len(items))
            return real_process(items, n)
        bot.process = watch
        bot.nap = lambda seconds: setattr(bot, "stopping", True)
        bot.run()
        self.assertEqual(sizes, [2, 2, 2, 1])

    def test_failed_images_are_listed_and_retried_into_the_line_they_failed_in(self):
        folder = make_folder(images=3)
        IntakeImage.objects.filter(file_name="cam_0.jpg").update(stage="cleaned")   # 1 waits for OCR
        self.fail_all("preprocess")                                                 # 2 fail in preprocessing
        self.fail_all("ocr")                                                        # 1 fails in OCR
        stage_queue.route_folder(folder, "manual", "No image could be read")
        listed = self.client.get("/api/pipeline/failed/?level=image").data
        self.assertEqual(sorted(i["failed_in"] for i in listed), ["ocr", "preprocess", "preprocess"])
        self.assertEqual({s["stage"]: s["failed"] for s in self.client.get("/api/pipeline/").data["stages"]
                          }["preprocess"], 2)
        r = self.client.post("/api/pipeline/retry/", {"level": "image"}, format="json")
        self.assertEqual(r.data, {"moved": 3, "folders_reopened": 1})
        self.assertEqual(sorted(IntakeImage.objects.values_list("stage", flat=True)), ["cleaned", "new", "new"])
        folder.refresh_from_db()
        self.assertEqual(folder.stage, "reading")                 # decided again once they're through
        self.assertEqual(IntakeImage.objects.exclude(attempts=0).count(), 0)

    def test_retry_only_chosen_ids_and_never_reopens_a_done_folder(self):
        done = make_folder("done_car", images=1)
        self.fail_all("preprocess")
        IntakeFolder.objects.filter(pk=done.pk).update(stage="done")
        other = make_folder("other", images=2)
        failed = self.fail_all("preprocess")
        r = self.client.post("/api/pipeline/retry/", {"level": "image", "ids": [failed[0].id]}, format="json")
        self.assertEqual(r.data["moved"], 1)
        self.assertEqual(IntakeImage.objects.filter(folder=other, stage="failed").count(), 1)
        self.client.post("/api/pipeline/retry/", {"level": "image"}, format="json")
        self.assertEqual(IntakeImage.objects.get(folder=done).stage, "failed")   # its trip is already made
        self.assertEqual(self.client.post("/api/pipeline/retry/", {"level": "x"}, format="json").status_code, 400)

    def test_failed_folders_go_back_to_the_llm_or_trip_line(self):
        a, b = make_folder("a", images=1), make_folder("b", images=1)
        IntakeFolder.objects.filter(pk=a.pk).update(stage="needs_llm")
        IntakeFolder.objects.filter(pk=b.pk).update(stage="needs_trip")
        self.fail_all("llm")
        self.fail_all("trip")
        self.client.post("/api/pipeline/retry/", {"level": "folder"}, format="json")
        self.assertEqual(dict(IntakeFolder.objects.values_list("name", "stage")), {"a": "needs_llm", "b": "needs_trip"})


from unittest.mock import patch  # noqa: E402

from core.models import Folder  # noqa: E402
from core.ocr_results import decide  # noqa: E402


def ocr_bot(name="ocr-t", **row):
    """A real OCR bot object, with the fake OCR API answering instantly."""
    Bot.objects.create(name=name, stage="ocr", desired_running=True, **row)
    bot = StageBot(name, "ocr")
    bot.bot_id = Bot.objects.get(name=name).id
    bot.ctx.api_cfg = {**bot.ctx.api_cfg, "mock": True, "mock_latency_seconds": 0, "retries": 1,
                       "retry_delay_seconds": 0}
    bot.nap = lambda seconds: setattr(bot, "stopping", True)
    return bot


class OcrStageTests(TestCase):
    """The OCR stage does what the classic bots did: the real API call, per bot account."""

    def setUp(self):
        self.folder = make_folder("car", images=3)
        IntakeImage.objects.update(stage="cleaned")

    def test_reads_every_image_and_routes_the_folder_with_its_result(self):
        bot = ocr_bot()
        bot.run()
        images = list(IntakeImage.objects.all())
        self.assertTrue(all(i.stage == "read" and i.read_by == "ocr-t" for i in images))
        self.assertTrue(all(i.duration_ms is not None and i.api_attempts == 1 for i in images))
        self.assertTrue(any(i.plate for i in images))
        folder = IntakeFolder.objects.get()
        self.assertIn(folder.stage, ("needs_trip", "needs_llm", "manual", "discard"))
        self.assertIsNotNone(folder.read_at)
        result = Folder.objects.get()                              # shown on the Folders page
        self.assertEqual((result.name, result.processed_by, result.images.count()), ("car", "ocr-t", 3))
        self.assertEqual(result.final_plate, folder.plate)

    def test_route_follows_the_confidence(self):
        imgs = list(IntakeImage.objects.order_by("id"))
        for i, (plate, conf) in zip(imgs, [("AB12", 0.95), ("AB12", 0.7), ("", None)]):
            i.stage, i.plate_number, i.confidence = "read", plate, conf
        cfg = {"trip_if_confidence_at_least": 0.9}
        self.assertEqual(decide(imgs, cfg)[0], "needs_trip")
        self.assertEqual(decide(imgs, {"trip_if_confidence_at_least": 0.99})[0], "needs_llm")
        # only the best plate's confidence counts: 0.95+ trip, 0.79+ LLM, 0.40+ manual, lower discard
        for best, to in [(0.95, "needs_trip"), (0.94, "needs_llm"), (0.79, "needs_llm"), (0.78, "manual"),
                         (0.40, "manual"), (0.39, "discard")]:
            imgs[0].confidence, imgs[1].confidence = best, min(best, 0.3)
            self.assertEqual(decide(imgs, {})[0], to, best)
        for i in imgs:
            i.plate_number = ""
        self.assertEqual(decide(imgs, cfg)[:2], ("discard", "No plate found in 3 image(s)"))
        imgs[2].stage = "failed"           # the API could not answer one image: it may hold the plate
        self.assertEqual(decide(imgs, cfg)[:2],
                         ("manual", "No plate found in 2 image(s), and 1 image(s) could not be read by the OCR API"))
        for i in imgs:
            i.stage = "failed"
        self.assertEqual(decide(imgs, cfg)[:2], ("manual", "No image could be read by the OCR API"))

    def _read_with_confidence(self, confidence):
        IntakeImage.objects.update(stage="read", plate_number="AB12", confidence=confidence)
        return IntakeFolder.objects.get()

    def test_llm_switched_off_sends_unclear_folders_to_manual(self):
        from core.ocr_results import finish_folder
        stage_queue.set_enabled("llm", False)
        self.assertTrue(finish_folder(self._read_with_confidence(0.8), {}))      # 0.8 would go to the LLM
        folder = IntakeFolder.objects.get()
        self.assertEqual((folder.stage, folder.ocr_route), ("manual", "manual"))
        self.assertTrue(folder.route_reason.startswith("LLM is switched off"))
        self.assertTrue(Folder.objects.get().reason.startswith("LLM is switched off"))

    def test_llm_switched_off_moves_waiting_folders_and_on_again_uses_the_llm(self):
        from core.ocr_results import finish_folder
        IntakeFolder.objects.update(stage="needs_llm")                           # waits for the LLM
        self.assertEqual(stage_queue.set_enabled("llm", False), 1)
        folder = IntakeFolder.objects.get()
        self.assertEqual((folder.stage, folder.route_reason), ("manual", "LLM is switched off"))
        stage_queue.set_enabled("llm", True)
        self.assertEqual(IntakeFolder.objects.get().stage, "manual")             # not brought back
        other = make_folder("next", images=1)
        IntakeImage.objects.filter(folder=other).update(stage="read", plate_number="AB12", confidence=0.8)
        finish_folder(other, {})
        self.assertEqual(IntakeFolder.objects.get(name="next").stage, "needs_llm")

    def test_llm_switched_off_leaves_clear_folders_alone(self):
        from core.ocr_results import finish_folder
        stage_queue.set_enabled("llm", False)
        finish_folder(self._read_with_confidence(0.97), {})
        self.assertEqual(IntakeFolder.objects.get().stage, "needs_trip")

    def test_the_plate_confidence_is_the_one_used(self):
        from pipeline.api_client import parse_response
        two = {"plate_": [{"text": "111", "confidance": 99, "plate_conf": 50},
                          {"text": "222", "confidance": 60, "plate_conf": 82}]}
        self.assertEqual((parse_response(two)["plate_number"], parse_response(two)["confidence"]), ("222", 0.82))
        general_only = {"plate_": [{"text": "333", "confidance": 94}]}       # the general confidence is never used
        self.assertIsNone(parse_response(general_only)["confidence"])

    def test_city_names_are_written_one_way(self):
        from pipeline.api_client import normalize_city, parse_response
        for sent, saved in [("Dubai", "Dubai"), ("DXB", "Dubai"), (" dubai ", "Dubai"), ("Abu Dhabi", "Abu Dhabi"),
                            ("AUH", "Abu Dhabi"), ("Ras Al Khaimah", "RAK"), ("ras_al_khaimah", "RAK"),
                            ("Umm Al Quwain", "UAQ"), ("Umm Al Qaiwain", "UAQ"), ("Saudi Arabia", "KSA"),
                            ("BHR", "Bahrain"), ("Oman", "Oman"), ("Mars  City", "Mars City"), ("", ""), (None, "")]:
            self.assertEqual(normalize_city(sent), saved, sent)
        answer = {"plate_": [{"text": "12345", "category": "A", "cityName": "Ras Al Khaimah", "plate_conf": 97}]}
        self.assertEqual(parse_response(answer)["plate_city"], "RAK")
        self.assertEqual(answer["plate_"][0]["cityName"], "Ras Al Khaimah")      # PAR's own answer is kept as sent

    def test_confidence_limits_must_stay_in_order(self):
        now = stage_queue.settings_of("ocr")           # whatever settings.yaml says today
        over_trip = min(1.0, now["trip_if_confidence_at_least"] + 0.01)
        over_llm = now["llm_if_confidence_at_least"] + 0.01
        with self.assertRaises(ValueError) as bad:
            stage_queue.save_settings("ocr", {"llm_if_confidence_at_least": over_trip})      # above the trip limit
        self.assertIn("llm_if_confidence_at_least", bad.exception.args[0])
        with self.assertRaises(ValueError):
            stage_queue.save_settings("ocr", {"manual_if_confidence_at_least": over_llm})    # above the LLM limit
        now = stage_queue.save_settings("ocr", {"trip_if_confidence_at_least": 0.9, "llm_if_confidence_at_least": 0.5,
                                                "manual_if_confidence_at_least": 0.2})
        self.assertEqual([now[k] for k in stage_queue.CONFIDENCE_LIMITS], [0.9, 0.5, 0.2])

    def test_api_failure_is_retried_then_failed_and_the_folder_still_decided(self):
        stage_queue.save_settings("ocr", {"max_attempts": 2})      # as the Pipeline page does
        bot = ocr_bot()
        with patch("pipeline.api_client.recognize", side_effect=ConnectionError("API down")) as api:
            bot.run()                       # 1st try fails -> back in the line; 2nd try fails -> given up
        self.assertEqual(api.call_count, 3 * 2 * 2)                 # 3 images x 2 tries x (1 call + 1 retry)
        self.assertEqual(IntakeImage.objects.filter(stage="failed", failed_in="ocr", attempts=2).count(), 3)
        self.assertIn("API down", IntakeImage.objects.first().last_error)
        self.assertEqual(IntakeFolder.objects.get().stage, "manual")
        self.assertEqual(Bot.objects.get(name="ocr-t").failed, 6)

    def test_par_status_false_is_retried_and_never_counts_as_no_plate(self):
        from core.models import OcrCall
        from pipeline.api_client import STATUS_FALSE_ERROR, no_engine_answered, parse_response

        class Answer:
            status_code, is_error, text = 200, False, ""
            def json(self):
                return {"status": False, "plate_": []}

        for answer, failed in [({"status": False, "plate_": []}, True), ({"status": True, "plate_": []}, False),
                               ({"plate_": []}, False),                        # no status at all (the mock)
                               ({"status": False, "plate_": [{"text": "87728", "plate_conf": 96}]}, False)]:
            self.assertEqual(no_engine_answered(answer, parse_response(answer)), failed, answer)
        stage_queue.save_settings("ocr", {"max_attempts": 2})
        bot = ocr_bot()
        bot.ctx.api_cfg.update(mock=False, api_key="token", url="http://ocr.test/read", timeout_seconds=1,
                               retries=1, retry_delay_seconds=0)
        bot.refresh_account = lambda: True
        with patch("pipeline.api_client.image_to_base64", return_value="abcd"), \
             patch("pipeline.api_client.httpx.post", return_value=Answer()) as post:
            bot.run()
        self.assertEqual(post.call_count, 3 * 2 * 2)                 # 3 images x 2 tries x (1 call + 1 retry)
        self.assertEqual(IntakeImage.objects.filter(stage="failed").count(), 3)
        self.assertEqual(OcrCall.objects.filter(ok=False, error=STATUS_FALSE_ERROR).count(), 12)
        folder = IntakeFolder.objects.get()
        self.assertEqual((folder.stage, folder.route_reason), ("manual", "No image could be read by the OCR API"))

    def test_every_real_api_call_is_saved_as_an_ocr_call(self):
        import httpx
        from unittest.mock import patch
        from core.models import OcrCall

        class Answer:
            status_code, is_error, text = 200, False, ""
            def json(self):
                return {"plate_": [{"text": "87728", "category": "R", "cityName": "Dubai", "confidance": 99, "plate_conf": 90}],
                        "image": "x" * 5000}

        bot = ocr_bot()
        bot.ctx.api_cfg.update(mock=False, api_key="token", url="http://ocr.test/read", timeout_seconds=1)
        bot.refresh_account = lambda: True
        with patch("pipeline.api_client.image_to_base64", return_value="abcd"), \
             patch("pipeline.api_client.httpx.post",
                   side_effect=[httpx.ConnectError("down"), Answer(), Answer(), Answer()]):
            bot.run()
        self.assertEqual(IntakeImage.objects.filter(stage="read").count(), 3)
        self.assertEqual(OcrCall.objects.count(), 4)                 # 3 answers + the call that got none
        failed = OcrCall.objects.get(ok=False)
        self.assertEqual((failed.status_code, failed.raw_response), (None, None))
        self.assertIn("ConnectError", failed.error)
        call = OcrCall.objects.filter(ok=True).first()
        self.assertEqual((call.plate_code, call.plate_number, call.plate_city, call.confidence),
                         ("R", "87728", "Dubai", 0.9))
        read = IntakeImage.objects.filter(stage="read").first()
        self.assertEqual((read.plate, read.plate_city, read.confidence), ("R87728", "Dubai", 0.9))
        self.assertEqual((call.bot, call.url), ("ocr-t", "http://ocr.test/read"))
        self.assertTrue(call.raw_response["image"].endswith("[cut: 5000 characters]"))   # long text is cut
        self.assertEqual(len({c.image_id for c in OcrCall.objects.filter(ok=True)}), 3)  # one per image

    @override_settings()
    def test_real_api_without_account_waits_instead_of_failing(self):
        import os
        from unittest.mock import patch
        bot = ocr_bot()
        bot.ctx.api_cfg.update(mock=False, api_key="")
        with patch.dict(os.environ, {"OCR_API_KEY": "token"}):
            self.assertTrue(bot.refresh_account())                 # an API token is login enough
        patcher = patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("OCR_API_KEY", None)                        # whatever the local .env says
        self.assertFalse(bot.refresh_account())
        bot.run()
        self.assertEqual(IntakeImage.objects.filter(stage="cleaned").count(), 3)    # nothing taken
        self.assertTrue(BotEvent.objects.filter(message__contains="no API account").exists())
        row = Bot.objects.get(name="ocr-t")
        row.api_username = "acct"
        row.set_password("pw")
        row.rate_limit = 4
        row.save()
        self.assertTrue(bot.refresh_account())                     # edits on the Bots page apply live
        self.assertEqual(bot.ctx.credentials, ("acct", "pw"))
        self.assertEqual(bot.ctx.limiter.per_second, 4)

    def test_supervisor_routes_a_folder_nobody_finished(self):
        from core.housekeeping import route_forgotten_folders
        IntakeImage.objects.update(stage="read", plate_number="AB12", confidence=0.97, read_by="ocr-1")
        self.assertEqual(route_forgotten_folders(), 1)
        self.assertEqual(IntakeFolder.objects.get().stage, "needs_trip")
        self.assertEqual(route_forgotten_folders(), 0)   # exactly once



# ---------------------------------------------------------------- Docker mode: one bot = one container
from datetime import timedelta  # noqa: E402
from io import StringIO  # noqa: E402

from django.core.management import call_command  # noqa: E402
from django.core.management.base import CommandError  # noqa: E402


@override_settings(BOTS_MANAGED_BY="docker")
class DockerModeTests(APITestCase):
    """Bots are added and removed only by scaling containers; the web app pauses/resumes them."""

    def setUp(self):
        get_user_model().objects.create_user("sam", password="pass12345")
        token = self.client.post("/api/auth/login/", {"username": "sam", "password": "pass12345"},
                                 format="json").data["token"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token}")

    def alive(self, name, stage="ocr", ago=0, **kw):
        return Bot.objects.create(name=name, stage=stage, desired_running=True, state=Bot.State.RUNNING,
                                  last_heartbeat=timezone.now() - timedelta(seconds=ago), **kw)

    def test_web_app_cannot_add_or_scale_bots(self):
        self.assertEqual(self.client.post("/api/bots/", {"name": "ocr-x", "stage": "ocr"}, format="json").status_code, 403)
        r = self.client.post("/api/pipeline/ocr/scale/", {"count": 3}, format="json")
        self.assertEqual(r.status_code, 403)
        self.assertIn("--scale", r.json()["detail"])
        self.assertEqual(self.client.get("/api/pipeline/").data["bots_managed_by"], "docker")

    def test_only_the_row_of_a_gone_container_can_be_removed(self):
        running, gone = self.alive("ocr-abc"), self.alive("ocr-old", ago=3600)
        self.assertEqual(self.client.delete(f"/api/bots/{running.id}/").status_code, 403)
        self.assertEqual(self.client.delete(f"/api/bots/{gone.id}/").status_code, 204)
        self.assertEqual(list(Bot.objects.values_list("name", flat=True)), ["ocr-abc"])

    def test_stop_pauses_the_container_instead_of_ending_it(self):
        make_folder(images=2)
        IntakeImage.objects.update(stage="cleaned")
        bot = ocr_bot("ocr-c1")
        self.client.post(f"/api/bots/{bot.bot_id}/stop/")
        self.assertFalse(bot.should_stop())                       # the process keeps running...
        self.assertTrue(bot.wait_while_paused())                  # ...but takes no work
        self.assertEqual(Bot.objects.get(name="ocr-c1").current_task, "Paused from the web app")
        self.assertEqual(IntakeImage.objects.filter(stage="cleaned").count(), 2)
        self.client.post(f"/api/bots/{bot.bot_id}/start/")
        self.assertFalse(bot.wait_while_paused())                 # resumed
        bot.stopping = False              # (the test's nap() above marked it as stopping)
        bot.run()
        self.assertEqual(IntakeImage.objects.filter(stage="read").count(), 2)

    def test_container_environment_sets_the_api_account(self):
        with patch.dict("os.environ", {"BOT_API_USERNAME": "gate1", "BOT_API_PASSWORD": "pw1", "BOT_RATE_LIMIT": "2.5"}):
            bot = StageBot("ocr-env", "ocr")
            bot.register()
        row = Bot.objects.get(name="ocr-env")
        self.assertEqual((row.api_username, row.get_password(), row.rate_limit), ("gate1", "pw1", 2.5))

    def test_housekeeper_numbers_readers_and_removes_gone_bots(self):
        self.alive("reader-b", stage="reader")
        self.alive("reader-a", stage="reader")
        self.alive("reader-z", stage="reader", ago=600)           # gone: not counted, then removed
        self.alive("ocr-old", ago=3600)
        call_command("housekeeper", "--once", stdout=StringIO())
        self.assertEqual(dict(Bot.objects.values_list("name", "shard")), {"reader-a": "1/2", "reader-b": "2/2"})

    def test_housekeeper_keeps_the_supervisors_bots_when_docker_has_its_turn_on_the_same_database(self):
        # make docker-local-up: the bots of `make start` are only switched off, their rows must survive
        self.alive("ocr-1", ago=3600, host="my-laptop", api_username="gate1")       # a supervisor bot, off for an hour
        self.alive("ocr-0123456789ab", ago=3600, host="0123456789ab")              # a container that is gone
        call_command("housekeeper", "--once", stdout=StringIO())
        self.assertEqual(list(Bot.objects.values_list("name", "api_username")), [("ocr-1", "gate1")])

    def test_supervisor_ignores_the_bots_of_containers(self):
        from core.management.commands import bot_supervisor
        mine = self.alive("ocr-1", ago=3600, host=bot_supervisor.HOST)
        self.alive("ocr-0123456789ab", ago=3600, host="0123456789ab")              # left behind by docker-local-down
        command = bot_supervisor.Command()
        command.procs, command.stop_asked, command.restarting, command.crashes = {}, {}, set(), {}
        command.bcfg = {"stale_after_seconds": 30, "stop_grace_seconds": 60}
        started = []
        with patch.object(command, "start", side_effect=lambda bot: started.append(bot.name)):
            command.reconcile()
        self.assertEqual(started, [mine.name])

    def test_supervisor_refuses_in_docker_mode(self):
        with self.assertRaisesMessage(CommandError, "housekeeper"):
            call_command("bot_supervisor", "--yes")

    def test_housekeeper_in_development_never_removes_switched_off_bots(self):
        self.alive("ocr-off", ago=3600)                           # simply switched off for an hour
        folder = make_folder(images=1)
        IntakeImage.objects.update(stage="read", plate_number="AB12", confidence=0.95)
        with override_settings(BOTS_MANAGED_BY="supervisor"):
            out = StringIO()
            call_command("housekeeper", "--once", stdout=out)
        self.assertTrue(Bot.objects.filter(name="ocr-off").exists())      # kept
        folder.refresh_from_db()
        self.assertEqual(folder.stage, "needs_trip")                       # the safe chores ran
        self.assertIn("development", out.getvalue())

    def test_cleanly_stopped_container_is_removed_after_a_minute_but_a_paused_bot_never(self):
        stopped = self.alive("ocr-old", ago=90)
        Bot.objects.filter(pk=stopped.pk).update(state=Bot.State.STOPPED)          # container stopped
        paused = self.alive("ocr-paused", ago=1)
        Bot.objects.filter(pk=paused.pk).update(state=Bot.State.STOPPED, desired_running=False)
        just_stopped = self.alive("ocr-new", ago=10)
        Bot.objects.filter(pk=just_stopped.pk).update(state=Bot.State.STOPPED)     # maybe restarting
        call_command("housekeeper", "--once", stdout=StringIO())
        self.assertEqual(sorted(Bot.objects.values_list("name", flat=True)), ["ocr-new", "ocr-paused"])

    def test_reader_follows_the_shard_the_housekeeper_assigned(self):
        from bots.runner import ReaderBot
        bot = ReaderBot("reader-q", "")
        bot.register(shard="")
        Bot.objects.filter(name="reader-q").update(shard="2/3")
        bot.follow_assigned_shard()
        self.assertEqual(str(bot.shard), "2/3")
