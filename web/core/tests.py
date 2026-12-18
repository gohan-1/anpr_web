"""Tests for reviewer actions. Run from the web folder: python manage.py test core"""
from django.test import TestCase

from .models import Folder, Job, Route
from .services import ReviewError, apply_review


class ReviewServiceTests(TestCase):
    def setUp(self):
        job = Job.objects.create(input_path="/data")
        self.folder = Folder.objects.create(job=job, path="/data/v1", name="v1", route=Route.REVIEW,
                                            scenario="S7", final_plate="MH12AB1234", final_score=0.7)

    def test_approve(self):
        apply_review(self.folder, "approve", "sam")
        self.folder.refresh_from_db()
        self.assertEqual((self.folder.route, self.folder.reviewed_plate, self.folder.reviewed_by),
                         (Route.ACCEPTED, "MH12AB1234", "sam"))

    def test_correct_cleans_plate(self):
        apply_review(self.folder, "correct", "sam", "mh-12 ab 1284")
        self.folder.refresh_from_db()
        self.assertEqual(self.folder.reviewed_plate, "MH12AB1284")

    def test_correct_rejects_bad_format(self):
        with self.assertRaises(ReviewError):
            apply_review(self.folder, "correct", "sam", "ab")

    def test_reject(self):
        apply_review(self.folder, "reject", "sam")
        self.folder.refresh_from_db()
        self.assertEqual(self.folder.route, Route.NO_PLATE)

    def test_approve_without_plate_fails(self):
        self.folder.final_plate = ""
        with self.assertRaises(ReviewError):
            apply_review(self.folder, "approve", "sam")


# ---------------------------------------------------------------- API tests
from django.contrib.auth import get_user_model  # noqa: E402
from rest_framework.test import APITestCase  # noqa: E402

from .models import Image  # noqa: E402


class ApiTests(APITestCase):
    def setUp(self):
        get_user_model().objects.create_user("sam", password="pass12345")
        job = Job.objects.create(input_path="/data", folder_count=2)
        self.low = Folder.objects.create(job=job, path="/d/a", name="car_a", route=Route.REVIEW,
                                         scenario="S7", final_plate="MH12AB1234", final_score=0.7)
        self.ok = Folder.objects.create(job=job, path="/d/b", name="car_b", route=Route.ACCEPTED,
                                        scenario="S1", final_plate="KA01CD5678", final_score=0.95)
        Image.objects.create(folder=self.low, path="/missing.jpg", file_name="cam_1.jpg", sha256="x",
                             quality=0.8, plate_number="MH12AB1234", confidence=0.7, final_score=0.73)

    def login(self):
        r = self.client.post("/api/auth/login/", {"username": "sam", "password": "pass12345"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {r.data['token']}")

    def test_needs_login(self):
        self.assertEqual(self.client.get("/api/stats/").status_code, 401)

    def test_wrong_password(self):
        r = self.client.post("/api/auth/login/", {"username": "sam", "password": "nope"}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_stats(self):
        self.login()
        r = self.client.get("/api/stats/")
        self.assertEqual(r.data["total"], 2)
        self.assertEqual(r.data["routes"]["review"], 1)
        self.assertIn("accept_score", r.data["thresholds"])

    def test_folder_list_filters(self):
        self.login()
        r = self.client.get("/api/folders/", {"route": "review"})
        self.assertEqual([f["name"] for f in r.data["results"]], ["car_a"])
        r = self.client.get("/api/folders/", {"q": "ka01"})
        self.assertEqual([f["name"] for f in r.data["results"]], ["car_b"])

    def test_review_next_and_approve(self):
        self.login()
        r = self.client.get("/api/review/next/")
        self.assertEqual((r.data["name"], r.data["queue_left"], len(r.data["images"])), ("car_a", 1, 1))
        r = self.client.post(f"/api/folders/{self.low.id}/review/", {"action": "approve"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["folder"]["route"], "accepted")
        self.assertEqual(self.client.get("/api/review/next/").status_code, 204)   # queue empty

    def test_bad_correction_returns_400(self):
        self.login()
        r = self.client.post(f"/api/folders/{self.low.id}/review/", {"action": "correct", "plate": "ab"},
                             format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("doesn't match", r.data["detail"])

    def test_logout_kills_token(self):
        self.login()
        self.assertEqual(self.client.post("/api/auth/logout/").status_code, 204)
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 401)


# ---------------------------------------------------------------- bots
from pathlib import Path  # noqa: E402

from .models import Bot  # noqa: E402


def make_bot(name="ocr-1", stage="ocr", **kw):
    bot = Bot(name=name, stage=stage, api_username="acct", **kw)
    bot.set_password("s3cret")
    bot.save()
    return bot


class BotApiTests(APITestCase):
    """The Bots page: every bot belongs to a stage; OCR bots carry their own API account."""

    def setUp(self):
        get_user_model().objects.create_user("sam", password="pass12345")
        token = self.client.post("/api/auth/login/", {"username": "sam", "password": "pass12345"}, format="json").data["token"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token}")

    def test_password_is_encrypted(self):
        bot = make_bot()
        self.assertNotIn("s3cret", bot.api_password_encrypted)
        self.assertEqual(Bot.objects.get().get_password(), "s3cret")

    def test_create_ocr_bot_with_account_never_returns_password(self):
        r = self.client.post("/api/bots/", {"name": "ocr-gate1", "stage": "ocr", "api_username": "acct",
                                            "password": "pw", "rate_limit": 2}, format="json")
        self.assertEqual(r.status_code, 201)
        self.assertNotIn("password", r.data)
        self.assertNotIn("api_password_encrypted", r.data)
        self.assertTrue(r.data["has_account"])
        self.assertFalse(r.data["desired_running"])          # created switched off

    def test_create_validates(self):
        r = self.client.post("/api/bots/", {"name": "bad name!", "stage": "nope", "api_username": "a",
                                            "rate_limit": -1}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(set(r.data), {"name", "stage", "rate_limit"})
        half = self.client.post("/api/bots/", {"name": "ocr-x", "stage": "ocr", "api_username": "a"}, format="json")
        self.assertIn("password", half.data)                   # a username needs its password
        dup = self.client.post("/api/bots/", {"name": "ocr-x", "stage": "trip"}, format="json")
        self.assertEqual(dup.status_code, 201)
        self.assertIn("name", self.client.post("/api/bots/", {"name": "ocr-x", "stage": "llm"}, format="json").data)

    def test_any_stage_without_account(self):
        for stage in ("reader", "preprocess", "ocr", "llm", "trip"):
            r = self.client.post("/api/bots/", {"name": f"{stage}-a", "stage": stage}, format="json")
            self.assertEqual(r.status_code, 201, r.data)
        self.assertFalse(Bot.objects.get(name="ocr-a").api_password_encrypted)

    def test_edit_account_and_rate_limit_but_never_the_stage(self):
        bot = make_bot()
        r = self.client.patch(f"/api/bots/{bot.id}/", {"rate_limit": 5, "password": "new-pw"}, format="json")
        self.assertEqual(r.data["rate_limit"], 5)
        self.assertEqual(Bot.objects.get().get_password(), "new-pw")
        self.client.patch(f"/api/bots/{bot.id}/", {"rate_limit": 1}, format="json")     # no password: kept
        self.assertEqual(Bot.objects.get().get_password(), "new-pw")
        self.assertIn("stage", self.client.patch(f"/api/bots/{bot.id}/", {"stage": "llm"}, format="json").data)
        r = self.client.patch(f"/api/bots/{bot.id}/", {"api_username": ""}, format="json")   # remove the account
        self.assertFalse(r.data["has_account"])

    def test_list_filters_by_stage(self):
        make_bot("ocr-1")
        make_bot("trip-1", stage="trip")
        names = [b["name"] for b in self.client.get("/api/bots/?stage=trip").data["results"]]
        self.assertEqual(names, ["trip-1"])

    def test_start_stop_delete(self):
        bot = make_bot()
        self.assertTrue(self.client.post(f"/api/bots/{bot.id}/start/").data["desired_running"])
        self.assertFalse(self.client.post(f"/api/bots/{bot.id}/stop/").data["desired_running"])
        self.client.post(f"/api/bots/{bot.id}/start/")
        Bot.objects.filter(pk=bot.pk).update(state=Bot.State.RUNNING)
        r = self.client.delete(f"/api/bots/{bot.id}/")
        self.assertEqual(r.status_code, 202)                 # running: asked to finish, then removed
        self.assertTrue(Bot.objects.get().delete_requested)
        self.assertEqual(self.client.post(f"/api/bots/{bot.id}/start/").status_code, 409)
        stopped = make_bot("idle")
        self.assertEqual(self.client.delete(f"/api/bots/{stopped.id}/").status_code, 204)   # removed now


# ============================================================================ reset_results
from django.contrib.auth import get_user_model as _get_user_model  # noqa: E402
from django.core.management import CommandError, call_command  # noqa: E402
from django.utils import timezone  # noqa: E402

from .models import BotEvent, IntakeFolder, IntakeImage, StageSettings  # noqa: E402
from .ocr_results import save_result  # noqa: E402


def registered(name, stage="done", image_stage="read"):
    f = IntakeFolder.objects.create(path=f"/d/{name}", name=name, source="t", accuracy="high", priority=1,
                                    image_count=1, stage=stage)
    IntakeImage.objects.create(folder=f, file_name="a.jpg", path=f"/d/{name}/a.jpg", size_bytes=1, sha256=name,
                               modified_at=timezone.now(), stage=image_stage, plate_number="AB12", confidence=0.9,
                               read_by="ocr-1")
    save_result(f, list(f.images.all()), "test")
    return f


class PipelineHistoryTests(APITestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        self.client.force_authenticate(get_user_model().objects.create_user("flow", password="x"))

    def test_history_fills_quiet_minutes_with_zero(self):
        from core import stage_queue
        stage_queue.record("ocr", 7, 2)
        data = self.client.get("/api/pipeline/history/?minutes=10").json()
        self.assertEqual(len(data["minutes"]), 10)
        self.assertEqual(data["stages"]["ocr"]["done"], [0] * 9 + [7])
        self.assertEqual(data["stages"]["ocr"]["failed"], [0] * 9 + [2])
        self.assertEqual(data["stages"]["reader"]["done"], [0] * 10)

    def test_live_shows_what_bots_hold_and_the_newest_folders(self):
        from django.utils import timezone
        from core.models import IntakeFolder, IntakeImage
        now = timezone.now()
        folder = IntakeFolder.objects.create(path="/d/car_1", name="car_1", source="data", accuracy="high", priority=1,
                                             stage="needs_trip", ocr_route="trip", plate_code="R", plate_number="87728",
                                             confidence=0.97, read_at=now, image_count=3)
        common = dict(folder=folder, path="/d/car_1/x.jpg", size_bytes=1, sha256="a", modified_at=now)
        IntakeImage.objects.create(file_name="a.jpg", stage="ocr_running", taken_by="ocr-1", taken_at=now, **common)
        IntakeImage.objects.create(file_name="b.jpg", stage="cleaned", **common)
        IntakeImage.objects.create(file_name="c.jpg", stage="read", plate_number="87728", confidence=0.97,
                                   duration_ms=400, api_attempts=2, **common)
        data = self.client.get("/api/pipeline/live/").json()
        self.assertEqual(data["holding"]["ocr-1"]["items"], ["a.jpg"])
        self.assertIsNotNone(data["stages"]["ocr"]["oldest_waiting_seconds"])
        self.assertIsNone(data["stages"]["llm"]["oldest_waiting_seconds"])
        self.assertEqual(data["ocr"], {"sample": 1, "avg_ms": 400, "slowest_ms": 400, "retried": 1, "no_plate": 0,
                                       "avg_confidence": 0.97})
        self.assertEqual(data["routed_last_minute"], {"trip": 1, "llm": 0, "manual": 0, "discard": 0, "wrong_direction": 0})
        self.assertEqual(data["recent"][0]["plate"], "R87728")

    def test_routes_lists_each_way_apart_and_keeps_a_folder_after_it_moves_on(self):
        from django.utils import timezone
        from core.models import IntakeFolder
        now = timezone.now()
        for n, (route, stage) in enumerate([("trip", "done"), ("llm", "done"), ("llm", "needs_llm"), ("discard", "discard")]):
            IntakeFolder.objects.create(path=f"/d/r{n}", name=f"car_{n}", source="data", accuracy="high", priority=1,
                                        stage=stage, ocr_route=route, plate_number=f"87{n}", confidence=0.7,
                                        read_at=now, image_count=2)
        data = self.client.get("/api/pipeline/routes/?route=llm").json()
        self.assertEqual(data["counts"], {"trip": 1, "llm": 2, "manual": 0, "discard": 1, "wrong_direction": 0})
        self.assertEqual({f["name"]: f["stage"] for f in data["results"]}, {"car_1": "done", "car_2": "needs_llm"})
        self.assertEqual(data["limits"], {"trip": 0.95, "llm": 0.79, "manual": 0.4})
        self.assertEqual(self.client.get("/api/pipeline/routes/?route=llm&q=872").json()["count"], 1)
        self.assertEqual(self.client.get("/api/pipeline/routes/").json()["route"], "trip")
        self.assertEqual(self.client.get("/api/pipeline/routes/?route=x").status_code, 400)

    def test_ocr_report_counts_failures_latency_and_load(self):
        from datetime import timedelta
        from django.utils import timezone
        from core.models import IntakeFolder, IntakeImage, OcrCall
        now = timezone.now()
        folder = IntakeFolder.objects.create(path="/d/rep", name="rep", source="data", accuracy="high", priority=1)
        image = IntakeImage.objects.create(folder=folder, file_name="a.jpg", path="/d/rep/a.jpg", size_bytes=1,
                                           sha256="r", modified_at=now, stage="cleaned")
        base = now.replace(second=0, microsecond=0) - timedelta(minutes=3)      # a whole minute, so the test is exact
        def call(at, ms, ok, status=200, **more):
            OcrCall.objects.create(image=image, bot="ocr-1", called_at=at, duration_ms=ms, ok=ok, status_code=status, **more)
        for n in range(40):                                   # a quiet minute: 40 s of calls = under 1 at once, all good
            call(base - timedelta(minutes=10) + timedelta(seconds=n), 1000, True, plate_number="87728")
        for n in range(40):                                   # a busy minute: 160 s of calls = 2 at once, half fail
            call(base + timedelta(seconds=n), 4000, n % 2 == 0, 200 if n % 2 == 0 else 503,
                 error="" if n % 2 == 0 else "HTTP 503", raw_response={"message": "All servers failed"})
        call(base + timedelta(seconds=50), None, False, None, error="ConnectTimeout: timed out")
        data = self.client.get("/api/ocr/report/?minutes=60").json()
        s = data["summary"]
        self.assertEqual((s["calls"], s["ok"], s["failed"], s["no_answer"]), (81, 60, 21, 1))
        self.assertEqual((s["p50_ms"], s["failed_p50_ms"], s["images_waiting"]), (1000, 4000, 1))
        self.assertEqual(data["errors"][0], {"reason": "HTTP 503: All servers failed", "count": 20, "share": 0.9524})
        self.assertEqual(data["errors"][1]["reason"], "ConnectTimeout")
        light, heavy = data["load"][0], data["load"][-1]
        self.assertEqual((light["label"], light["failure_rate"], light["good_per_minute"]), ("under 1", 0.0, 40.0))
        self.assertEqual((heavy["label"], heavy["failed"], heavy["p50_ms"], heavy["good_per_minute"]), ("1–2", 21, 4000, 20.0))
        self.assertEqual(sum(p["ok"] + p["failed"] for p in data["series"]["points"]), 81)
        self.assertEqual(sum(b["ok"] + b["failed"] for b in data["latency"]), 80)        # the timeout has no duration
        self.assertEqual(data["bots"][0]["name"], "ocr-1")
        self.assertIn("More calls at once means more failures", [a["title"] for a in data["advice"]])
        self.assertEqual(self.client.get("/api/ocr/report/?minutes=x").status_code, 400)

    def test_history_checks_minutes(self):
        self.assertEqual(self.client.get("/api/pipeline/history/?minutes=abc").status_code, 400)
        self.assertEqual(len(self.client.get("/api/pipeline/history/?minutes=1").json()["minutes"]), 5)


from datetime import timedelta  # noqa: E402


class TuningTests(APITestCase):
    """The Tuning page: a verdict per stage, and test runs that can be compared."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        self.client.force_authenticate(get_user_model().objects.create_user("tuner", password="x"))

    def _image(self, n, stage="cleaned"):
        from django.utils import timezone
        from core.models import IntakeFolder, IntakeImage
        folder = IntakeFolder.objects.create(path=f"/d/t{n}", name=f"t{n}", source="data", accuracy="high", priority=1)
        return IntakeImage.objects.create(folder=folder, file_name="a.jpg", path=f"/d/t{n}/a.jpg", size_bytes=1,
                                          sha256=f"t{n}", modified_at=timezone.now(), stage=stage)

    def test_each_stage_gets_a_verdict(self):
        from django.utils import timezone
        from core.models import IntakeFolder, OcrCall, StageMinute
        make_bot("ocr-1", desired_running=True, state="running", rate_limit=0.5)
        make_bot("ocr-2", desired_running=True, state="running")
        make_bot("trip-1", "trip", desired_running=True, state="running")
        for n in range(3):
            self._image(n)                                                   # 3 images wait for OCR
        IntakeFolder.objects.filter(name="t0").update(stage="needs_llm")      # 1 folder waits for the LLM, no LLM bot
        minute = timezone.now().replace(second=0, microsecond=0) - timedelta(minutes=2)
        StageMinute.objects.create(stage="ocr", minute=minute, done=30, failed=70)
        image = self._image(9, stage="read")
        for n in range(100):                                                  # OCR failures are counted per call
            OcrCall.objects.create(image=image, bot="ocr-1", called_at=minute + timedelta(seconds=n % 60),
                                   duration_ms=1000, ok=n < 30, status_code=200 if n < 30 else 503)
        data = self.client.get("/api/tuning/?minutes=60").json()
        by = {s["stage"]: s for s in data["stages"]}
        self.assertEqual([s["stage"] for s in data["stages"]], ["reader", "preprocess", "ocr", "llm", "trip"])
        self.assertEqual({k: v["verdict"] for k, v in by.items()},
                         {"reader": "idle", "preprocess": "idle", "ocr": "failing", "llm": "stopped", "trip": "idle"})
        ocr = by["ocr"]
        self.assertEqual((ocr["bots_on"], ocr["bots_running"], ocr["parallel"], ocr["at_once"]), (2, 2, 8, 16))
        self.assertEqual((ocr["rate_limits"], ocr["calls_per_second_cap"]), ([0.5, 0], None))
        self.assertEqual((ocr["waiting"], ocr["done"], ocr["failed"], ocr["failure_rate"]), (3, 30, 70, 0.7))
        self.assertEqual((ocr["failures_counted_in"], ocr["attempts"], by["trip"]["failures_counted_in"]), ("calls", 100, "folders"))
        self.assertEqual([n["title"] for n in data["advice"]][:2],
                         ["OCR fails a lot", "LLM: 1 folders wait, but no bot is running"])
        self.assertEqual(sum(p["done"] for p in data["series"]["stages"]["ocr"]), 30)
        self.assertEqual(self.client.get("/api/tuning/?minutes=x").status_code, 400)

    def test_the_slowest_line_is_the_bottleneck(self):
        from django.utils import timezone
        from core.models import StageMinute
        make_bot("ocr-1", desired_running=True, state="running")
        for n in range(200):
            self._image(n)
        minute = timezone.now().replace(second=0, microsecond=0) - timedelta(minutes=1)
        StageMinute.objects.create(stage="ocr", minute=minute, done=10, failed=0)
        ocr = {s["stage"]: s for s in self.client.get("/api/tuning/").json()["stages"]}["ocr"]
        self.assertEqual(ocr["verdict"], "bottleneck")
        self.assertGreater(ocr["minutes_to_empty"], 10)

    def test_test_runs_are_measured_and_the_best_is_marked(self):
        from django.utils import timezone
        from core.models import OcrCall, TuningRun
        make_bot("ocr-1", desired_running=True, state="running")
        image = self._image(1)
        now = timezone.now()

        def run(name, start_ago, minutes, ok, failed):
            start = now - timedelta(minutes=start_ago)
            r = TuningRun.objects.create(stage="ocr", name=name, started_at=start,
                                         ends_at=start + timedelta(minutes=minutes), settings={"bots_on": 1})
            for n in range(ok + failed):
                OcrCall.objects.create(image=image, bot="ocr-1", called_at=start + timedelta(seconds=10 + n),
                                       duration_ms=2000, ok=n < ok, status_code=200 if n < ok else 503)
            return r
        run("light", 60, 10, ok=100, failed=0)
        run("heavy", 40, 10, ok=50, failed=150)
        run("too short", 20, 1, ok=5, failed=0)
        runs = {r["name"]: r for r in self.client.get("/api/tuning/").json()["runs"]}
        light, heavy = runs["light"]["result"], runs["heavy"]["result"]
        self.assertEqual((light["done"], light["per_minute"], light["failure_rate"], light["p50_ms"]), (100, 10.0, 0.0, 2000))
        self.assertEqual((heavy["done"], heavy["failed"], heavy["per_minute"], heavy["failure_rate"]), (50, 150, 5.0, 0.75))
        self.assertEqual(heavy["at_once"], round(200 * 2000 / (10 * 60_000), 1))
        self.assertEqual({k: (v["best"], v["enough"], v["running"]) for k, v in runs.items()},
                         {"light": (True, True, False), "heavy": (False, True, False), "too short": (False, False, False)})

    def _trip_run(self, bots, parallel, done, failed=0, minutes=10):
        """A finished test run of the trip stage with this setting and this much work."""
        from django.utils import timezone
        from core.models import StageMinute, TuningRun
        self._runs = getattr(self, "_runs", 0) + 1
        start = (timezone.now() - timedelta(days=1)).replace(second=0, microsecond=0) + timedelta(hours=self._runs)
        TuningRun.objects.create(stage="trip", name=f"run {self._runs}", started_at=start,
                                 ends_at=start + timedelta(minutes=minutes),
                                 settings={"bots_on": bots, "bots_running": bots, "parallel": parallel})
        StageMinute.objects.create(stage="trip", minute=start + timedelta(minutes=1), done=done, failed=failed)

    def _best(self, stage="trip"):
        return {b["stage"]: b for b in self.client.get("/api/tuning/").json()["best"]}[stage]

    def test_best_setting_without_runs_says_where_to_start(self):
        best = self._best()
        self.assertEqual((best["status"], best["best"], best["next"]["name"]),
                         ("untested", None, "1 bot × 4 at the same time"))

    def test_best_setting_keeps_searching_until_a_bigger_setting_does_not_help(self):
        self._trip_run(1, 4, done=100)
        best = self._best()
        self.assertEqual((best["status"], best["best"]["name"], best["next"]["name"]),
                         ("searching", "1 bot × 4 at the same time", "2 bots × 4 at the same time"))
        self._trip_run(2, 4, done=200)                       # twice as fast: worth it, still no limit
        self.assertEqual((self._best()["status"], self._best()["best"]["bots"], self._best()["next"]["bots"]), ("searching", 2, 3))
        self._trip_run(3, 4, done=210)                       # only 5% faster: not worth a third bot
        best = self._best()
        self.assertEqual((best["status"], best["best"]["name"], best["best"]["per_minute"]),
                         ("found", "2 bots × 4 at the same time", 20.0))
        self.assertEqual((best["limit"]["bots"], best["limit"]["reason"], best["next"]),
                         (3, "only 5% faster (21.0 a minute)", None))

    def test_best_setting_never_picks_a_setting_that_fails_a_lot(self):
        self._trip_run(1, 4, done=100)
        self._trip_run(4, 4, done=300, failed=200)           # fastest, but 40% failed
        best = self._best()
        self.assertEqual((best["status"], best["best"]["bots"], best["limit"]["reason"]), ("found", 1, "40% failed"))
        self.assertEqual(best["next"]["name"], "2 bots × 4 at the same time")     # between 1 and 4 bots: not tested yet

    def test_best_setting_when_everything_fails_says_go_smaller(self):
        self._trip_run(2, 4, done=50, failed=50)
        best = self._best()
        self.assertEqual((best["status"], best["best"], best["next"]["name"]),
                         ("too_much", None, "1 bot × 4 at the same time"))

    def test_best_setting_same_setting_twice_is_one_point_and_kafka_caps_the_bots(self):
        self._trip_run(1, 4, done=100)
        self._trip_run(1, 4, done=200)
        best = self._best()
        self.assertEqual((best["tested"], best["best"]["runs"], best["best"]["per_minute"]), (1, 2, 15.0))
        with patch.dict("os.environ", {"ANPR_OCR_MODE": "kafka"}):
            ocr = self._best("ocr")
        self.assertIn("6 partitions", ocr["limits"][0])

    def test_start_stop_and_delete_a_run(self):
        make_bot("ocr-1", desired_running=True, state="running")
        make_bot("ocr-2", desired_running=True, state="running")
        r = self.client.post("/api/tuning/runs/", {"stage": "ocr", "minutes": 10}, format="json")
        self.assertEqual(r.status_code, 201)
        first = r.json()["runs"][0]
        self.assertEqual((first["name"], first["running"], first["settings"]["at_once"], first["started_by"]),
                         ("2 bots × 8 at the same time", True, 16, "tuner"))
        second = self.client.post("/api/tuning/runs/", {"stage": "ocr", "name": "again"}, format="json").json()
        self.assertEqual([(x["name"], x["running"]) for x in second["runs"]],
                         [("again", True), ("2 bots × 8 at the same time", False)])    # the first one was ended
        stopped = self.client.post(f"/api/tuning/runs/{second['id']}/stop/").json()
        self.assertFalse(stopped["runs"][0]["running"])
        self.assertEqual(self.client.delete(f"/api/tuning/runs/{second['id']}/").status_code, 204)
        self.assertEqual(self.client.delete(f"/api/tuning/runs/{second['id']}/").status_code, 404)
        self.assertEqual(self.client.post("/api/tuning/runs/999/stop/").status_code, 404)
        for bad in ({"stage": "nope"}, {"stage": "ocr", "minutes": 0}, {"stage": "ocr", "minutes": "ten"}):
            self.assertEqual(self.client.post("/api/tuning/runs/", bad, format="json").status_code, 400)


class ResetResultsTests(TestCase):
    def setUp(self):
        self.user = _get_user_model().objects.create_user("keep-me", password="x")
        self.bot = make_bot("ocr-1")
        Bot.objects.filter(pk=self.bot.pk).update(processed=2, failed=1)
        BotEvent.objects.create(bot=self.bot, message="hello")
        StageSettings.objects.create(stage="ocr", values={"batch_size": 7})
        registered("ocr_1")
        registered("ocr_2")
        registered("ocr_3", stage="reading", image_stage="ocr_running")     # a bot is reading it now

    def test_reset_all_deletes_results_and_keeps_bots_settings_and_users(self):
        call_command("reset_results", "--yes", stdout=open("/dev/null", "w"))
        self.assertEqual((IntakeFolder.objects.count(), IntakeImage.objects.count(), Folder.objects.count(),
                          Image.objects.count(), BotEvent.objects.count()), (0, 0, 0, 0, 0))
        bot = Bot.objects.get()
        self.assertEqual((bot.name, bot.processed, bot.failed), ("ocr-1", 0, 0))
        self.assertTrue(bot.api_password_encrypted)                   # API account kept
        self.assertEqual(StageSettings.objects.get().values, {"batch_size": 7})
        self.assertTrue(_get_user_model().objects.filter(username="keep-me").exists())

    def test_reprocess_one_folder_deletes_only_that_folder(self):
        call_command("reset_results", "--folder", "ocr_1", "--yes", stdout=open("/dev/null", "w"))
        self.assertEqual(sorted(IntakeFolder.objects.values_list("name", flat=True)), ["ocr_2", "ocr_3"])
        self.assertEqual(sorted(Folder.objects.values_list("name", flat=True)), ["ocr_2", "ocr_3"])
        self.assertEqual(Image.objects.count(), 2)

    def test_folder_a_bot_is_working_on_is_not_touched(self):
        with self.assertRaises(CommandError):                          # only match is being read -> nothing to do
            call_command("reset_results", "--folder", "ocr_3", "--yes", stdout=open("/dev/null", "w"))
        self.assertTrue(IntakeFolder.objects.filter(name="ocr_3").exists())

    def test_reprocessed_folder_is_registered_again_by_the_next_scan(self):
        import tempfile
        from services.reader.scanner import Shard, Source, scan_source
        with tempfile.TemporaryDirectory() as d:
            car = Path(d).resolve() / "ocr_9"
            car.mkdir()
            (car / "a.jpg").write_bytes(b"x")
            src = Source(name="t", path=Path(d).resolve(), accuracy="high", priority=1)
            scan = lambda: scan_source(src, Shard.parse("1/1"), "test", extensions={".jpg"},   # noqa: E731
                                       min_age_seconds=0, workers=1).registered
            self.assertEqual(scan(), 1)
            self.assertEqual(scan(), 0)                                   # known: not again
            call_command("reset_results", "--folder", str(car), "--yes", stdout=open("/dev/null", "w"))
            self.assertEqual(scan(), 1)                                   # registered again, images back at the start
            self.assertEqual(IntakeImage.objects.get(folder__path=str(car)).stage, "new")

    def test_unknown_folder_is_an_error(self):
        with self.assertRaises(CommandError):
            call_command("reset_results", "--folder", "nope", "--yes", stdout=open("/dev/null", "w"))


# ---------------------------------------------------------------- environments and safety
from unittest.mock import patch  # noqa: E402

from django.core.management import call_command  # noqa: E402
from django.core.management.base import CommandError  # noqa: E402
from django.test import override_settings  # noqa: E402


class EnvironmentTests(APITestCase):
    def setUp(self):
        get_user_model().objects.create_user("sam", password="pass12345")

    def login(self):
        r = self.client.post("/api/auth/login/", {"username": "sam", "password": "pass12345"}, format="json")
        self.assertEqual(r.status_code, 200)      # signing in works even when read-only
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {r.data['token']}")

    def test_env_endpoint_is_public_and_hides_password(self):
        r = self.client.get("/api/env/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(set(r.data), {"env", "read_only", "database"})

    @override_settings(READ_ONLY=True, ANPR_ENV="production")
    def test_read_only_blocks_every_change(self):
        self.login()
        self.assertEqual(self.client.get("/api/stats/").status_code, 200)        # reading is fine
        r = self.client.post("/api/bots/", {"name": "x", "api_username": "a", "password": "p"}, format="json")
        self.assertEqual(r.status_code, 403)
        self.assertIn("read-only", r.json()["detail"])
        self.assertEqual(self.client.post("/admin/core/bot/add/").status_code, 403)   # admin too

    @override_settings(READ_ONLY=True, ANPR_ENV="production")
    def test_read_only_blocks_commands(self):
        with self.assertRaisesMessage(CommandError, "read-only"):
            call_command("reset_results", "--yes")
        with self.assertRaisesMessage(CommandError, "read-only"):
            call_command("bot_supervisor", "--yes")

    @override_settings(IS_LOCAL=False, ANPR_ENV="staging")
    def test_staging_needs_typed_confirmation(self):
        registered("car_1")
        quiet = open("/dev/null", "w")
        with patch("builtins.input", side_effect=["yes"]):               # "yes" is not enough
            with self.assertRaisesMessage(CommandError, "Cancelled"):
                call_command("reset_results", stdout=quiet)
        self.assertEqual(IntakeFolder.objects.count(), 1)
        with patch("builtins.input", side_effect=["staging", "yes"]):    # the name is, then the usual "yes"
            call_command("reset_results", stdout=quiet)
        self.assertEqual(IntakeFolder.objects.count(), 0)

    @override_settings(IS_LOCAL=False, ANPR_ENV="production")
    def test_scripts_need_yes_and_local_only_commands_refuse(self):
        with self.assertRaisesMessage(CommandError, "--yes"):
            call_command("migrate", interactive=False, verbosity=0)
        with self.assertRaisesMessage(CommandError, "only runs on local"):
            call_command("seed_demo")
        with self.assertRaisesMessage(CommandError, "only works on local"):
            call_command("flush", interactive=False)


# ---------------------------------------------------------------- Django admin
class AdminPagesTests(TestCase):
    """Every admin list and edit page opens: catches a wrong field name in admin.py."""

    def test_every_admin_page_opens(self):
        from django.contrib import admin as django_admin
        from django.urls import reverse
        from django.utils import timezone
        from .models import BotEvent, IntakeFolder, IntakeImage, OcrCall, StageMinute, StageSettings

        boss = get_user_model().objects.create_superuser("boss", password="pass12345")
        self.client.force_login(boss)
        bot = make_bot()
        BotEvent.objects.create(bot=bot, message="hi")
        f = IntakeFolder.objects.create(path="/d/a", name="a", source="t", accuracy="high", priority=1)
        image = IntakeImage.objects.create(folder=f, file_name="x.jpg", path="/d/a/x.jpg", size_bytes=1, sha256="s",
                                           modified_at=timezone.now())
        OcrCall.objects.create(image=image, called_at=timezone.now(), status_code=200, ok=True, plate_code="R", plate_number="87728")
        StageMinute.objects.create(stage="ocr", minute=timezone.now())
        StageSettings.objects.create(stage="ocr", values={"batch_size": 5})
        result = Folder.objects.create(path="/d/a", name="a")
        Image.objects.create(folder=result, path="/d/a/x.jpg", file_name="x.jpg", sha256="s")
        Job.objects.create(input_path="/d")
        from .models import VerificationLog
        VerificationLog.objects.create(folder=f, kind="discard", decided_at=timezone.now(), action_type=3,
                                       status="dry_run", record={"ActionType": 3})
        for model in django_admin.site._registry:
            if model._meta.app_label != "core":
                continue
            info = (model._meta.app_label, model._meta.model_name)
            self.assertEqual(self.client.get(reverse("admin:%s_%s_changelist" % info)).status_code, 200, model)
            obj = model.objects.first()
            self.assertEqual(self.client.get(reverse("admin:%s_%s_change" % info, args=[obj.pk])).status_code, 200, model)
        page = self.client.get(reverse("admin:core_bot_change", args=[bot.pk])).content.decode()
        self.assertNotIn(bot.api_password_encrypted, page)            # the encrypted password is never shown


class ApiDocsTests(APITestCase):
    """Swagger (/api/docs/) works and the schema has no warnings: every view is described."""

    def test_schema_is_complete_and_valid(self):
        from io import StringIO
        out = StringIO()
        call_command("spectacular", "--validate", "--fail-on-warn", stdout=out, stderr=StringIO())
        schema = out.getvalue()
        for path in ("/api/auth/login/", "/api/bots/{id}/start/", "/api/pipeline/{stage}/scale/",
                     "/api/pipeline/retry/", "/api/folders/{id}/review/"):
            self.assertIn(path + ":", schema)

    def test_swagger_and_redoc_pages_open_without_login(self):
        self.assertEqual(self.client.get("/api/docs/").status_code, 200)
        self.assertEqual(self.client.get("/api/redoc/").status_code, 200)
        self.assertEqual(self.client.get("/api/schema/").status_code, 200)

from .models import TracedFunction  # noqa: E402


class LogApiTests(APITestCase):
    """The Logs page reads the log files: listed, filtered, and never a file outside the folder."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        (self.dir / "ocr-1.log").write_text(
            "2026-11-23 10:00:01,100 INFO    bots.handlers: ocr image=a.jpg folder_id=1 -> code=R number=87728\n"
            "2026-11-23 10:00:03,300 ERROR   bots.runner: bot_id=1 1 of 3 items failed\n"
            "Traceback (most recent call last):\n"
            "  boom\n")
        (self.dir / "web.log").write_text(
            "2026-11-23 10:00:02,200 INFO    core.ocr_results: decide folder=car_1 images=3 -> needs_trip\n")
        (self.dir / "ocr-1.log.1").write_text("2026-11-22 09:00:00,000 INFO    bots.runner: old part\n")
        (self.dir / "secret.txt").write_text("not a log")
        user = get_user_model().objects.create_user("logs", password="x")
        self.client.force_authenticate(user)
        settings_now = override_settings(LOG_DIR=self.dir, LOG_FILE=self.dir / "web.log", TIME_ZONE="UTC")
        settings_now.enable()
        self.addCleanup(settings_now.disable)

    def test_files_are_listed_without_other_files(self):
        r = self.client.get("/api/logs/")
        self.assertEqual([f["name"] for f in r.data["files"]], ["ocr-1.log", "web.log", "ocr-1.log.1"])
        self.assertTrue(r.data["saving"])

    def test_all_files_are_mixed_by_time_newest_first(self):
        r = self.client.get("/api/logs/lines/")
        self.assertEqual([e["file"] for e in r.data["entries"]], ["ocr-1.log", "web.log", "ocr-1.log"])
        self.assertIn("Traceback", r.data["entries"][0]["message"])            # the traceback stays with its line
        self.assertEqual(r.data["entries"][0]["time"], "2026-11-23T10:00:03.300000Z")

    def test_level_and_words_filter(self):
        r = self.client.get("/api/logs/lines/", {"level": "ERROR"})
        self.assertEqual([e["level"] for e in r.data["entries"]], ["ERROR"])
        r = self.client.get("/api/logs/lines/", {"q": "DECIDE folder=car_1"})
        self.assertEqual((r.data["matched"], r.data["scanned"]), (1, 3))
        r = self.client.get("/api/logs/lines/", {"file": "ocr-1.log.1"})
        self.assertEqual(r.data["entries"][0]["message"], "old part")

    def test_only_log_files_of_the_folder_can_be_read(self):
        for name in ("../settings.py", "secret.txt", "/etc/passwd", "nothing.log"):
            self.assertEqual(self.client.get("/api/logs/lines/", {"file": name}).status_code, 404)
        self.assertEqual(self.client.get("/api/logs/lines/", {"level": "LOUD"}).status_code, 400)

    def test_login_is_needed(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get("/api/logs/").status_code, 401)
        self.assertEqual(self.client.get("/api/logs/lines/").status_code, 401)
        self.assertEqual(self.client.get("/api/logs/functions/").status_code, 401)

    def test_lines_of_one_function(self):
        (self.dir / "ocr-2.log").write_text(
            "2026-11-23 11:00:00,000 INFO    core.ocr_results _decide:45: TRACE call images=[] cfg={}\n"
            "2026-11-23 11:00:00,001 INFO    core.ocr_results _decide:45: TRACE return ('manual', 'x', None) seconds=0.0001\n"
            "2026-11-23 11:00:00,002 INFO    core.ocr_results decide:31: decide folder=car_1 -> manual\n")
        r = self.client.get("/api/logs/lines/", {"function": "core.ocr_results._decide"})
        self.assertEqual([(e["function"], e["line"], e["trace"]) for e in r.data["entries"]],
                         [("_decide", 45, True), ("_decide", 45, True)])
        self.assertIn({"name": "core.ocr_results._decide", "lines": 2}, r.data["functions"])
        self.assertEqual(self.client.get("/api/logs/lines/", {"trace": "1"}).data["matched"], 2)
        old = self.client.get("/api/logs/lines/", {"file": "web.log"}).data["entries"][0]     # a line without a function
        self.assertEqual((old["function"], old["where"]), ("", "core.ocr_results"))


class TracingTests(APITestCase):
    """A function switched to "detailed" on the Logs page logs every call: inputs, result, time."""

    def setUp(self):
        from pipeline import tracing
        self.client.force_authenticate(get_user_model().objects.create_user("tracer", password="x"))
        self.addCleanup(lambda: (TracedFunction.objects.all().delete(), tracing.refresh(force=True)))

    def decide(self):
        from types import SimpleNamespace
        from .ocr_results import _decide
        image = SimpleNamespace(stage="read", plate="R87728", confidence=0.95, file_name="a.jpg")
        return _decide([image], {"trip_if_confidence_at_least": 0.85, "api_key": "do-not-print"})

    def test_switch_on_logs_the_call_and_its_result_then_off_is_silent(self):
        names = [f["name"] for f in self.client.get("/api/logs/functions/").data["functions"]]
        for expected in ("core.ocr_results._decide", "pipeline.api_client.parse_response", "bots.handlers.ocr",
                         "services.reader.scanner.register", "core.stage_queue.take"):
            self.assertIn(expected, names)
        with self.assertNoLogs("core.ocr_results", level="INFO"):
            self.decide()                                                    # off: nothing extra
        r = self.client.post("/api/logs/functions/", {"name": "core.ocr_results._decide", "traced": True}, format="json")
        self.assertTrue(next(f for f in r.data["functions"] if f["name"] == "core.ocr_results._decide")["traced"])
        with self.assertLogs("core.ocr_results", level="INFO") as logs:
            self.assertEqual(self.decide()[0], "needs_trip")
        call, result = logs.records
        self.assertEqual((call.funcName, result.funcName), ("_decide", "_decide"))   # filed under the function itself
        self.assertIn("TRACE call images=[", call.getMessage())
        self.assertIn("confidence=0.95", call.getMessage())
        self.assertIn("'api_key': ***", call.getMessage())                   # secrets are never written
        self.assertNotIn("do-not-print", call.getMessage())
        self.assertIn("TRACE return ('needs_trip'", result.getMessage())
        self.assertIn("seconds=", result.getMessage())
        self.client.post("/api/logs/functions/", {"name": "*", "traced": False}, format="json")
        with self.assertNoLogs("core.ocr_results", level="INFO"):
            self.decide()

    def test_an_error_inside_a_traced_function_is_logged_and_still_raised(self):
        from .ocr_results import _decide
        self.client.post("/api/logs/functions/", {"name": "core.ocr_results._decide", "traced": True}, format="json")
        with self.assertLogs("core.ocr_results", level="INFO") as logs, self.assertRaises(TypeError):
            _decide(None, {})
        self.assertIn("TRACE raised TypeError", logs.records[-1].getMessage())
        self.assertIsNotNone(logs.records[-1].exc_info)

    def test_unknown_function_is_refused(self):
        r = self.client.post("/api/logs/functions/", {"name": "os.system", "traced": True}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(TracedFunction.objects.count(), 0)
