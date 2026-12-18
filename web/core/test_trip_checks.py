"""The trip-check count report (pipeline/trip_checks.py, manage.py trip_check_report). Count only."""
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from core.management.commands.trip_check_report import collect
from core.models import IntakeFolder, IntakeImage
from pipeline import trip_checks


def answer(engines=4, chars=(99, 98, 97), city="Dubai", code="R", platetype="private", text="12345"):
    plate = {"text": text, "category": code, "cityName": city, "plate_conf": 97, "platetype": platetype,
             "plate_detail": [{"char": str(n), "conf": c} for n, c in enumerate(chars)]}
    return {"status": True, "engine_matched": engines, "plate_": [plate]}


def trip_folder(name, par, route="trip", days_ago=0):
    folder = IntakeFolder.objects.create(path=f"/data/{name}", name=name, source="t", accuracy="low", priority=1,
                                         ocr_route=route, plate_code="R", plate_number="12345", confidence=0.97,
                                         read_at=timezone.now() - timezone.timedelta(days=days_ago))
    IntakeImage.objects.create(folder=folder, file_name="a.jpg", path=f"/data/{name}/a.jpg", size_bytes=1,
                               sha256=name, modified_at=timezone.now(), stage="read", plate_code="R",
                               plate_number="12345", confidence=0.97, api_response=par)
    return folder


class TripChecksTests(TestCase):
    def test_each_check(self):
        self.assertEqual(trip_checks.look(answer())["fails"], [])
        self.assertEqual(trip_checks.look(answer(engines=1))["fails"], ["few_engines"])
        self.assertEqual(trip_checks.look(answer(chars=(99, 94.9)))["fails"], ["low_char"])
        self.assertEqual(trip_checks.look(answer(chars=(99, 95)))["fails"], [])           # 95 itself passes
        self.assertEqual(trip_checks.look(answer(city="Saudi Arabia"))["fails"], [])        # KSA is in the list
        self.assertEqual(trip_checks.look(answer(city="Mars"))["fails"], ["city_not_in_list"])
        self.assertEqual(trip_checks.look(answer(city="Ras Al Khaimah"))["city"], "RAK")
        self.assertEqual(trip_checks.look(answer(code=""))["fails"], ["no_code"])
        self.assertEqual(trip_checks.look(answer(code="", platetype="Taxi"))["fails"], [])  # taxis have no code
        old = answer()
        del old["engine_matched"], old["plate_"][0]["plate_detail"]
        self.assertEqual(trip_checks.look(old)["missing"], ["engines", "min_char"])        # missing != failing
        self.assertEqual(trip_checks.look(old)["fails"], [])
        self.assertEqual(trip_checks.look({})["missing"], ["plate"])

    def test_report_counts_only_recent_trips_and_changes_nothing(self):
        trip_folder("good", answer())
        trip_folder("one_engine", answer(engines=1))
        trip_folder("mars", answer(city="Mars", engines=1))
        trip_folder("old", answer(engines=1), days_ago=30)              # outside the 7 days
        trip_folder("manual", answer(engines=1), route="manual")        # not a trip
        before = list(IntakeFolder.objects.values_list("id", "stage", "ocr_route").order_by("id"))
        r = collect(7, trip_checks.MIN_ENGINES, trip_checks.MIN_CHAR_CONF)
        self.assertEqual((r["trips"], r["any"]), (3, 2))
        self.assertEqual(r["fails"], {"few_engines": 2, "city_not_in_list": 1})
        self.assertEqual(r["cities"], {"Mars": 1})
        self.assertEqual(sorted(r["examples"]["few_engines"]), ["mars", "one_engine"])
        self.assertEqual(collect(7, 1, 95)["fails"], {"city_not_in_list": 1})             # other limits
        out = StringIO()
        call_command("trip_check_report", stdout=out)
        self.assertIn("Trips in the last 7 day(s): 3", out.getvalue())
        self.assertIn("fails ANY check", out.getvalue())
        self.assertEqual(list(IntakeFolder.objects.values_list("id", "stage", "ocr_route").order_by("id")), before)
