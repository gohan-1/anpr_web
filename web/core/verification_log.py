"""
The verification server (the C# Image Review Bot's server, `save-verification-log-bot`): one record per BOT
decision, in exactly the format the C# bot sends (its CorrectionLog), saved in VerificationLog.

PHASE 1 (this file): the records are BUILT and SAVED, never sent. Phase 2 (login / save / logout and a sender)
comes once the server team gives a bot account and confirms the server accepts our records.

    our decision                               ActionType   corrected plate sent
    trip (OCR sure, or the LLM sure)               1          the trip's plate
    manual review (OCR / LLM unsure, API failed)   5          the newest machine read (LLM, else OCR), prefilled
    discard (no plate)                             3          none
    wrong direction                                3          what OCR read

    A trip a PERSON decided (our Review page) is not a bot decision and gets no record.
    A folder waiting for the LLM gets its record once the LLM answered (it then goes to trip or manual).

Switches (config/settings.yaml, block verification_server; the env file wins):
    enabled   false = no record is made at all                            ANPR_VERIFY_ENABLED=1/0
    dry_run   true  = records are saved with status "dry_run", never sent  ANPR_VERIFY_DRY_RUN=1/0

Like ManualEntry and Trip rows: the bots make the record right after deciding, and the housekeeper makes
any that were missed, but only for decisions of the last `look_back_minutes` (so switching this on never
makes records for old folders).
"""
from __future__ import annotations

import logging
import os
from datetime import timedelta

from django.db.models import Exists, OuterRef
from django.utils import timezone

from pipeline.config import load_config

from .models import IntakeFolder, ManualEntry, Trip, VerificationLog

logger = logging.getLogger(__name__)

ACTIONS = {"trip": 1, "manual": 5, "discard": 3, "wrong_direction": 3}
DEFAULTS = {"enabled": False, "dry_run": True, "look_back_minutes": 60}


def _flag(env: str, value) -> bool:
    text = os.environ.get(env, "").strip().lower()
    return text in ("1", "true", "yes", "on") if text else bool(value)


def settings() -> dict:
    """{"enabled", "dry_run", "look_back_minutes", "user_name"} from settings.yaml, the env file winning."""
    block = {**DEFAULTS, **(load_config().get("verification_server") or {})}
    return {"enabled": _flag("ANPR_VERIFY_ENABLED", block["enabled"]),
            "dry_run": _flag("ANPR_VERIFY_DRY_RUN", block["dry_run"]),
            "look_back_minutes": int(block["look_back_minutes"]),
            "user_name": os.environ.get("VERIFY_BOT_USER", "")}


def _int(text) -> int:
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return 0


def _time(moment) -> str:
    return timezone.localtime(moment).strftime("%Y-%m-%d %H:%M:%S") if moment else ""


def _image_used(folder: IntakeFolder) -> str:
    """The image whose read the decision used: the folder's plate, most confident."""
    if not folder.plate_number:
        return ""
    best = (folder.images.filter(stage="read", plate_code=folder.plate_code, plate_number=folder.plate_number)
            .order_by("-confidence", "id").first())
    return best.file_name if best else ""


def build_record(folder: IntakeFolder, action: int, remarks: str, plate: dict, decided_at, user_name: str = "") -> dict:
    """The body of save-verification-log-bot, field for field as the C# bot builds it (VerifyTransaction).
    UserID and LoginID come from the login: 0 until phase 2 fills them when sending."""
    trigger = _int(folder.trigger_type)
    has_plate = bool(plate.get("number"))
    return {
        "ActionType": action,
        "UserType": "user",
        "TransactionID": folder.transaction_id,
        "AccessPointID": _int(folder.access_point_id),
        "AccessPointName": folder.entrance,
        "UserID": 0,
        "LocationID": _int(folder.location_id),
        "LocationName": folder.location,
        "EventDateTime": folder.event_time,
        "IsExit": 1 if folder.is_exit else 0,
        "ANPRMsg": folder.camera_message,
        "CapturedCode": folder.camera_plate_code,
        "CapturedPlateNo": folder.camera_plate_number,
        "CapturedCity": folder.camera_plate_city,
        "CorrectedCity": plate.get("city", ""),
        "CorrectedCode": plate.get("code", ""),
        "CorrectedPlateNo": plate.get("number", ""),
        "UserRemarks": remarks,
        "LoginID": 0,
        "FolderName": folder.name,
        "PlateReadTime": _time(folder.read_at),
        "ActionTime": _time(decided_at),
        "ReasonID": 0,
        "UserName": user_name,
        "TriggerType": trigger,
        # as the C# bot: the ANPR camera's flag when it triggered (0), else the LPR camera's
        "IsBackWard": _int(folder.anpr_focus_backward if trigger == 0 else folder.lpr_focus_backward),
        "Direction": folder.direction,
        "IsMMR": False,
        "least_priority": False,             # needs the server's MySQL (tbl_verification_at_last): not connected
        "image_name": _image_used(folder),
        "parkonic_ocr_mismatch": action == 5 and has_plate,      # a read, but not sure enough
        "parkonic_ocr_noresult": action == 5 and not has_plate,  # no usable read at all
    }


def _plate(code, number, city) -> dict:
    return {"code": code or "", "number": number or "", "city": city or ""}


def _row(folder: IntakeFolder, kind: str, decided_at, remarks: str, plate: dict, cfg: dict, **link) -> VerificationLog:
    action = ACTIONS[kind]
    remarks = (remarks or "")[:500]
    return VerificationLog(
        folder=folder, kind=kind, decided_at=decided_at, transaction_id=folder.transaction_id,
        action_type=action, remarks=remarks, created_at=timezone.now(),
        status=VerificationLog.Status.DRY_RUN if cfg["dry_run"] else VerificationLog.Status.WAITING,
        record=build_record(folder, action, remarks, plate, decided_at, cfg["user_name"]), **link)


def open_missing(folder_ids=None, limit: int = 500) -> int:
    """Makes the record of every bot decision that has none. With folder_ids: only those folders (a bot just
    decided them); without: every decision of the last look_back_minutes (the housekeeper). Returns how many."""
    cfg = settings()
    if not cfg["enabled"]:
        return 0
    since = timezone.now() - timedelta(minutes=cfg["look_back_minutes"])
    rows = []

    trips = Trip.objects.exclude(plate_source=Trip.Source.MANUAL).filter(verification_log=None).select_related("folder")
    entries = ManualEntry.objects.filter(verification_log=None).select_related("folder")
    stopped = (IntakeFolder.objects.filter(stage__in=["discard", "wrong_direction"]).exclude(read_at=None)
               .exclude(Exists(VerificationLog.objects.filter(folder=OuterRef("pk"), kind=OuterRef("stage"),
                                                              decided_at=OuterRef("read_at")))))
    if folder_ids is not None:
        ids = list(folder_ids)
        trips, entries, stopped = trips.filter(folder_id__in=ids), entries.filter(folder_id__in=ids), stopped.filter(id__in=ids)
    else:
        trips, entries = trips.filter(created_at__gte=since), entries.filter(created_at__gte=since)
        stopped = stopped.filter(read_at__gte=since)

    for t in trips.order_by("id")[:limit]:
        rows.append(_row(t.folder, "trip", t.created_at, t.came_from, _plate(t.plate_code, t.plate_number, t.plate_city),
                         cfg, trip=t))
    for e in entries.order_by("id")[:limit]:
        asked_llm = bool(e.folder.llm_answered_at and e.llm_plate_number)
        plate = (_plate(e.llm_plate_code, e.llm_plate_number, e.llm_plate_city) if asked_llm
                 else _plate(e.ocr_plate_code, e.ocr_plate_number, e.ocr_plate_city))
        rows.append(_row(e.folder, "manual", e.created_at, e.came_from, plate, cfg, manual_entry=e))
    for f in stopped.order_by("id")[:limit]:
        plate = _plate(f.plate_code, f.plate_number, f.plate_city) if f.stage == "wrong_direction" else _plate("", "", "")
        rows.append(_row(f, f.stage, f.read_at, f.route_reason, plate, cfg))

    if not rows:
        return 0
    before = VerificationLog.objects.count()
    # ignore_conflicts: if another bot made the same record a moment ago, the database keeps only one
    VerificationLog.objects.bulk_create(rows, ignore_conflicts=True)
    made = VerificationLog.objects.count() - before
    if made:
        logger.info("verification records made=%d dry_run=%s", made, cfg["dry_run"])
    return made


def open_safely(folder_ids=None) -> int:
    """open_missing that never raises: a problem here must never stop a folder from being routed."""
    try:
        return open_missing(folder_ids)
    except Exception as exc:
        logger.warning("Could not make the verification records now (%s); the housekeeper will", exc)
        return 0
