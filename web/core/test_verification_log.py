"""The verification server's records (core/verification_log.py), phase 1: built and saved, never sent."""
import os
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from core import verification_log
from core.models import IntakeFolder, ManualEntry, Trip, VerificationLog

from .test_direction import finished, read_folder

ON = {"ANPR_VERIFY_ENABLED": "1", "ANPR_VERIFY_DRY_RUN": "1"}
SITE = {"transaction_id": "10011794377906581", "location": "Mazaya Center", "location_id": "173",
        "entrance": "5655-Gate3 Entry1", "access_point_id": "5655", "event_time": "2026-11-11 08:01:29",
        "camera_plate_code": "L", "camera_plate_number": "AB12", "camera_plate_city": "Dubai",
        "camera_message": "L_CCL_", "trigger_type": "0", "anpr_focus_backward": "1", "lpr_focus_backward": "0"}


def folder_at(name, confidence, direction="", is_exit=False):
    folder = read_folder(name, confidence, direction, is_exit)
    IntakeFolder.objects.filter(pk=folder.pk).update(**SITE)
    return IntakeFolder.objects.get(pk=folder.pk)


class VerificationLogTests(TestCase):
    def test_switched_off_makes_nothing(self):
        with patch.dict(os.environ, {"ANPR_VERIFY_ENABLED": "0"}):
            finished(folder_at("car", 0.99))
            self.assertEqual(verification_log.open_missing(), 0)
        self.assertEqual(VerificationLog.objects.count(), 0)

    def test_each_decision_gets_its_action_like_the_csharp_bot(self):
        with patch.dict(os.environ, ON):
            sure = finished(folder_at("sure", 0.99))                  # trip
            unsure = finished(folder_at("unsure", 0.5))               # manual
            nothing = finished(folder_at("nothing", 0.1))             # discard
            wrong = finished(folder_at("wrong", 0.99, "reverse", False))   # wrong direction at an entry gate
        rows = {r.folder.name: r for r in VerificationLog.objects.all()}
        self.assertEqual({n: (r.kind, r.action_type, r.status) for n, r in rows.items()}, {
            "sure": ("trip", 1, "dry_run"), "unsure": ("manual", 5, "dry_run"),
            "nothing": ("discard", 3, "dry_run"), "wrong": ("wrong_direction", 3, "dry_run")})

        record = rows["sure"].record                                   # the C# bot's field names and values
        self.assertEqual({k: record[k] for k in ("TransactionID", "AccessPointID", "AccessPointName", "LocationID",
                                                 "LocationName", "IsExit", "EventDateTime", "UserType")},
                         {"TransactionID": "10011794377906581", "AccessPointID": 5655,
                          "AccessPointName": "5655-Gate3 Entry1", "LocationID": 173, "LocationName": "Mazaya Center",
                          "IsExit": 0, "EventDateTime": "2026-11-11 08:01:29", "UserType": "user"})
        self.assertEqual((record["CapturedCode"], record["CapturedPlateNo"], record["ANPRMsg"]), ("L", "AB12", "L_CCL_"))
        self.assertEqual((record["CorrectedCode"], record["CorrectedPlateNo"], record["CorrectedCity"]), ("L", "AB12", "Dubai"))
        self.assertEqual((record["TriggerType"], record["IsBackWard"], record["least_priority"]), (0, 1, False))
        self.assertEqual((record["UserID"], record["LoginID"]), (0, 0))         # filled by the login (phase 2)
        self.assertEqual(record["UserRemarks"], sure.route_reason)
        self.assertTrue(record["image_name"].startswith("cam_"))
        self.assertEqual(rows["unsure"].record["CorrectedPlateNo"], "AB12")     # prefilled for the user
        self.assertTrue(rows["unsure"].record["parkonic_ocr_mismatch"])
        self.assertEqual(rows["nothing"].record["CorrectedPlateNo"], "")
        self.assertEqual(rows["wrong"].record["CorrectedPlateNo"], "AB12")
        self.assertTrue(rows["wrong"].remarks.startswith("Wrong direction"))
        self.assertEqual(Trip.objects.count(), 1)                               # Kafka rows unchanged
        self.assertEqual(ManualEntry.objects.count(), 1)

    def test_once_per_decision_and_never_for_a_person_or_old_decisions(self):
        with patch.dict(os.environ, ON):
            finished(folder_at("sure", 0.99))
            self.assertEqual(verification_log.open_missing(), 0)               # already made: not again
            self.assertEqual(VerificationLog.objects.count(), 1)
            person = folder_at("person", 0.99)                                  # a person decided this trip
            Trip.objects.create(folder=person, accuracy="low", plate_number="AB12", plate_source=Trip.Source.MANUAL)
            old = folder_at("old", 0.99)                                        # a trip from before switching on
            Trip.objects.create(folder=old, accuracy="low", plate_number="AB12", plate_source=Trip.Source.OCR,
                                created_at=timezone.now() - timedelta(hours=3))
            self.assertEqual(verification_log.open_missing(), 0)               # housekeeper: last 60 minutes only
            Trip.objects.filter(folder=old).update(created_at=timezone.now())
            self.assertEqual(verification_log.open_missing(), 1)               # a recent one it does make
        self.assertEqual(sorted(VerificationLog.objects.values_list("folder__name", flat=True)), ["old", "sure"])

    def test_not_dry_run_waits_for_the_sender(self):
        with patch.dict(os.environ, {**ON, "ANPR_VERIFY_DRY_RUN": "0"}):
            finished(folder_at("sure", 0.99))
        self.assertEqual(VerificationLog.objects.get().status, "waiting")     # phase 2 sends these
