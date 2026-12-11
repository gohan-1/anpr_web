"""The direction check when a folder is finished (core/ocr_results.py). The rule itself: tests/test_reader.py."""
import os
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from core.models import IntakeFolder, ManualEntry, Trip, WrongDirection
from core.ocr_results import finish_folder

from .test_kafka_ocr import Captured, make_folder


def read_folder(name, confidence, direction="", is_exit=None):
    """A folder whose images are all through OCR, with the best plate AB12 at this confidence."""
    folder = make_folder(name, images=2, stage="read")
    folder.images.update(plate_number="AB12", plate_code="L", plate_city="Dubai", confidence=confidence)
    IntakeFolder.objects.filter(pk=folder.pk).update(direction=direction, is_exit=is_exit)
    return IntakeFolder.objects.get(pk=folder.pk)


def finished(folder) -> IntakeFolder:
    with Captured():                       # no real Kafka
        finish_folder(folder, {})
    return IntakeFolder.objects.get(pk=folder.pk)


class DirectionRoutingTests(TestCase):
    def test_a_wrong_direction_stops_the_folder_whatever_ocr_read(self):
        for n, confidence in enumerate((0.99, 0.85, 0.5, 0.1)):               # would be: trip, LLM, manual, discard
            with self.subTest(confidence=confidence):
                folder = finished(read_folder(f"car_{n}", confidence, "reverse", False))    # reverse at an ENTRY gate
                self.assertEqual((folder.stage, folder.ocr_route), ("wrong_direction", "wrong_direction"))
                self.assertIsNotNone(folder.finished_at)
                self.assertTrue(folder.route_reason.startswith('Wrong direction: "reverse" at an entry gate'))
        self.assertEqual(WrongDirection.objects.count(), 4)
        self.assertEqual((Trip.objects.count(), ManualEntry.objects.count()), (0, 0))     # none went on

    def test_the_row_keeps_the_direction_the_gate_and_the_plate(self):
        folder = finished(read_folder("car", 0.99, "forward", True))                      # forward at an EXIT gate
        row = WrongDirection.objects.get()
        self.assertEqual((row.folder_id, row.direction, row.is_exit, row.expected, row.accuracy),
                         (folder.id, "forward", True, "reverse, moving away, rear", folder.accuracy))
        self.assertEqual((row.plate_number, row.plate_code, row.plate_city, row.confidence), ("AB12", "L", "Dubai", 0.99))
        self.assertEqual(row.came_from, folder.route_reason)

    def test_a_right_direction_goes_on_as_always(self):
        for n, (direction, is_exit) in enumerate([("reverse", True), ("moving away", True), ("rear", True),
                                                  ("forward", False), ("approaching", False), ("front", False)]):
            with self.subTest(direction=direction, is_exit=is_exit):
                folder = finished(read_folder(f"car_{n}", 0.99, direction, is_exit))
                self.assertEqual((folder.stage, folder.ocr_route), ("needs_trip", "trip"))
        self.assertEqual(WrongDirection.objects.count(), 0)

    def test_a_folder_without_a_direction_is_not_checked(self):
        for n, (direction, is_exit) in enumerate([("", None), ("", True), ("reverse", None)]):
            folder = finished(read_folder(f"car_{n}", 0.99, direction, is_exit))
            self.assertEqual(folder.stage, "needs_trip")
        self.assertEqual(WrongDirection.objects.count(), 0)

    def test_switched_off_nothing_is_checked(self):
        with patch.dict(os.environ, {"ANPR_DIRECTION_CHECK": "0"}):
            folder = finished(read_folder("car", 0.99, "reverse", False))
        self.assertEqual((folder.stage, WrongDirection.objects.count()), ("needs_trip", 0))

    def test_decided_again_the_row_follows_the_new_decision(self):
        folder = finished(read_folder("car", 0.99, "reverse", False))
        IntakeFolder.objects.filter(pk=folder.pk).update(stage="reading")     # a retried image reopened it
        finished(IntakeFolder.objects.get(pk=folder.pk))
        self.assertEqual(WrongDirection.objects.count(), 1)                   # still one row, not two
        IntakeFolder.objects.filter(pk=folder.pk).update(stage="reading", is_exit=True)   # now the right gate
        folder = finished(IntakeFolder.objects.get(pk=folder.pk))
        self.assertEqual((folder.stage, WrongDirection.objects.count()), ("needs_trip", 0))

    def test_reset_results_empties_the_table(self):
        finished(read_folder("car", 0.99, "reverse", False))
        call_command("reset_results", "--yes", verbosity=0)
        self.assertEqual((WrongDirection.objects.count(), IntakeFolder.objects.count()), (0, 0))
