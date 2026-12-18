"""The ticket pages (core/tickets.py): every folder by what happened to it."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from core import tickets
from core.models import IntakeFolder, LlmCall, ManualEntry, Trip, WrongDirection

from .test_kafka_ocr import make_folder


def folder(name, route, stage, number="87728", confidence=0.9, **fields):
    f = make_folder(name, images=2, stage="read")
    IntakeFolder.objects.filter(pk=f.pk).update(
        ocr_route=route, stage=stage, plate_number=number, plate_code="R" if number else "",
        plate_city="Dubai" if number else "", confidence=confidence, read_at=timezone.now(),
        route_reason=f"reason of {name}", **fields)
    return IntakeFolder.objects.get(pk=f.pk)


class TicketTests(TestCase):
    def setUp(self):
        now = timezone.now() + timedelta(minutes=5)          # the LLM, the person and the trip come after OCR
        self.sure = folder("sure", "trip", "done", confidence=0.99)
        Trip.objects.create(folder=self.sure, accuracy="high", plate_number="87728", plate_code="R", plate_city="Dubai",
                            confidence=0.99, plate_source="ocr", sent_at=now, sent_to="anpr.trip")
        self.asked = folder("asked", "llm", "done", confidence=0.85, llm_plate_number="87729", llm_confidence=0.93,
                            llm_asked_at=now, llm_answered_at=now)
        LlmCall.objects.create(folder=self.asked, request_id=f"{self.asked.id}-1", asked_at=now, answered_at=now,
                               ok=True, plate_number="87729", confidence=0.93)
        Trip.objects.create(folder=self.asked, accuracy="high", plate_number="87729", confidence=0.93, plate_source="llm")
        self.unsure = folder("unsure", "llm", "manual", confidence=0.8)
        ManualEntry.objects.create(folder=self.unsure, came_from="LLM not sure", ocr_plate_number="87728")
        self.person = folder("person", "manual", "manual", confidence=0.5)
        ManualEntry.objects.create(folder=self.person, came_from="between limits", action="correct", plate_number="11111",
                                   entered_by="ana", entered_at=now)
        self.none = folder("none", "discard", "discard", number="", confidence=None)
        self.low = folder("low", "discard", "discard", confidence=0.2)
        self.broken = folder("broken", "trip", "failed", failed_in="trip", last_error="trip service down")
        self.wrong = folder("wrong", "wrong_direction", "wrong_direction", direction="reverse", is_exit=False)
        WrongDirection.objects.create(folder=self.wrong, accuracy="high", direction="reverse", is_exit=False,
                                      expected="forward, approaching, front", plate_number="87728", plate_code="R",
                                      confidence=0.9, came_from="Wrong direction")
        old = folder("old", "discard", "discard", confidence=0.1)
        IntakeFolder.objects.filter(pk=old.pk).update(read_at=now - timedelta(days=30))

    def names(self, kind, **kw):
        return [r["name"] for r in tickets.listing(kind, **kw)["results"]]

    def test_each_type_lists_its_own_tickets(self):
        self.assertEqual(sorted(self.names("trip")), ["asked", "sure"])
        self.assertEqual(sorted(self.names("llm")), ["asked", "unsure"])           # an LLM ticket is also on trip or manual
        self.assertEqual(sorted(self.names("manual")), ["person", "unsure"])
        self.assertEqual(sorted(self.names("discard")), ["low", "none", "old"])
        self.assertEqual(self.names("failed"), ["broken"])
        self.assertEqual(self.names("wrong_direction"), ["wrong"])

    def test_sub_filters_search_and_days(self):
        self.assertEqual(self.names("trip", sub="llm"), ["asked"])
        self.assertEqual(self.names("trip", sub="unsent"), ["asked"])
        self.assertEqual(self.names("llm", sub="to_manual"), ["unsure"])
        self.assertEqual(self.names("manual", sub="open"), ["unsure"])
        self.assertEqual(self.names("manual", sub="correct"), ["person"])
        self.assertEqual(self.names("discard", sub="no_plate"), ["none"])
        self.assertEqual(self.names("wrong_direction", sub="entry"), ["wrong"])
        self.assertEqual(self.names("wrong_direction", sub="exit"), [])
        self.assertEqual(self.names("wrong_direction", search="8772"), ["wrong"])
        IntakeFolder.objects.filter(pk=self.sure.pk).update(location="Mazaya Center", entrance="5655-Gate3 Entry1",
                                                            camera_ip="192.168.179.11", is_exit=False)
        self.assertEqual(self.names("trip", search="mazaya"), ["sure"])            # the location
        self.assertEqual(self.names("trip", search="gate3"), ["sure"])             # the gate
        self.assertEqual(self.names("trip", search="179.11"), ["sure"])            # the camera
        site = tickets.listing("trip", search="mazaya")["results"][0]["site"]
        self.assertEqual((site["location"], site["entrance"], site["camera_ip"], site["gate"]),
                         ("Mazaya Center", "5655-Gate3 Entry1", "192.168.179.11", "entry"))
        self.assertEqual(tickets.detail(self.sure.id)["site"]["location"], "Mazaya Center")
        IntakeFolder.objects.filter(pk=self.sure.pk).update(camera_plate_code="R", camera_plate_number="87728",
                                                            camera_plate_city="Dubai", camera_confidence="100",
                                                            camera_message="R_CCL_")
        self.assertEqual(tickets.detail(self.sure.id)["site"]["camera_plate"],          # the site camera's own read
                         {"code": "R", "number": "87728", "city": "Dubai", "confidence": 1.0, "message": "R_CCL_"})
        self.assertEqual(self.names("trip", search="87729"), ["asked"])            # the final plate
        self.assertEqual(self.names("manual", search="unsu"), ["unsure"])          # the folder name
        today = str(timezone.localdate())
        self.assertEqual(sorted(self.names("discard", day_from=today, day_to=today)), ["low", "none"])
        with self.assertRaises(ValueError):
            tickets.listing("trip", sub="nonsense")
        with self.assertRaises(ValueError):
            tickets.listing("trip", day_from="yesterday")

    def test_the_overview_counts_every_type_and_its_days(self):
        by_type = {t["type"]: t for t in tickets.overview()["types"]}
        self.assertEqual({k: v["total"] for k, v in by_type.items()},
                         {"trip": 2, "llm": 2, "manual": 2, "discard": 3, "wrong_direction": 1, "failed": 1})
        self.assertEqual((by_type["discard"]["today"], by_type["discard"]["last_7_days"]), (2, 2))   # "old" is 30 days back
        self.assertEqual((len(by_type["trip"]["daily"]), by_type["trip"]["daily"][-1]["count"]), (14, 2))
        self.assertEqual({s["key"]: s["count"] for s in by_type["manual"]["subs"]},
                         {"open": 1, "approve": 0, "correct": 1, "reject": 0})

    def test_one_ticket_shows_what_happened_in_order(self):
        d = tickets.detail(self.asked.id)
        self.assertEqual((d["types"], len(d["images"]), d["trip"]["source"]), (["trip", "llm"], 2, "llm"))
        self.assertEqual([e["what"] for e in d["timeline"]][:2], ["Registered", "OCR finished"])
        self.assertIn("LLM answered", [e["what"] for e in d["timeline"]])
        self.assertIn("Trip data made", [e["what"] for e in d["timeline"]])
        person = tickets.detail(self.person.id)
        self.assertIn("A person decided (ana)", [e["what"] for e in person["timeline"]])
        with self.assertRaises(LookupError):
            tickets.detail(999999)

    def test_the_api(self):
        client = APIClient()
        self.assertEqual(client.get("/api/tickets/").status_code, 401)
        client.force_authenticate(get_user_model().objects.create_user("u", password="p"))
        self.assertEqual(len(client.get("/api/tickets/").json()["types"]), 6)
        self.assertEqual(client.get("/api/tickets/manual/?sub=open").json()["count"], 1)
        self.assertEqual(client.get("/api/tickets/nonsense/").status_code, 404)
        self.assertEqual(client.get("/api/tickets/trip/?sub=nonsense").status_code, 400)
        self.assertEqual(client.get(f"/api/tickets/folder/{self.sure.id}/").json()["name"], "sure")
        self.assertEqual(client.get("/api/tickets/folder/999999/").status_code, 404)


class DirectionNumbersTests(TestCase):
    def test_how_many_have_a_direction_and_what_the_check_said(self):
        for n in range(3):
            folder(f"none_{n}", "trip", "done")                                            # no direction in the file
        folder("right", "trip", "done", direction="reverse", is_exit=True)
        folder("reading", "", "reading", direction="forward", is_exit=False)               # OCR not through yet
        for n in range(2):
            f = folder(f"wrong_{n}", "wrong_direction", "wrong_direction", direction="reverse", is_exit=False)
            WrongDirection.objects.create(folder=f, accuracy="high", direction="reverse", is_exit=False)
        numbers = tickets.direction_numbers()
        self.assertEqual({k: numbers[k] for k in ("folders", "with_direction", "without_direction", "right", "wrong", "waiting")},
                         {"folders": 7, "with_direction": 4, "without_direction": 3, "right": 1, "wrong": 2, "waiting": 1})
        self.assertEqual((numbers["with_direction_share"], numbers["wrong_share"]), (round(4 / 7, 4), 0.5))
        self.assertEqual(tickets.overview()["direction"], numbers)
        self.assertEqual(tickets.listing("wrong_direction")["direction"], numbers)
        self.assertNotIn("direction", tickets.listing("trip"))

    def test_no_folders_gives_zeros_and_no_shares(self):
        numbers = tickets.direction_numbers()
        self.assertEqual((numbers["folders"], numbers["with_direction"], numbers["with_direction_share"], numbers["wrong_share"]),
                         (0, 0, None, None))


class WrongDirectionTicketTests(TestCase):
    def test_the_row_and_the_ticket_say_what_was_wrong(self):
        f = folder("wrong", "wrong_direction", "wrong_direction", direction="forward", is_exit=True)
        WrongDirection.objects.create(folder=f, accuracy="high", direction="forward", is_exit=True,
                                      expected="reverse, moving away, rear", plate_number="87728", confidence=0.9)
        row = tickets.listing("wrong_direction")["results"][0]
        self.assertEqual((row["direction"], row["gate"], row["expected"], row["plate"]["number"]),
                         ("forward", "exit", "reverse, moving away, rear", "87728"))
        one = tickets.detail(f.id)
        self.assertEqual((one["types"], one["direction"], one["is_exit"]), (["wrong_direction"], "forward", True))
        self.assertEqual(one["wrong_direction"]["expected"], "reverse, moving away, rear")
        self.assertIn("Stopped: wrong direction", [e["what"] for e in one["timeline"]])
