"""
What happens to a folder once ALL its images are through OCR.

  1. its route is decided from the plates the OCR read (settings.yaml stages.ocr):
       a plate with confidence >= trip_if_confidence_at_least  -> needs_trip (create the trip)
       a plate, but less sure                                  -> needs_llm  (the LLM decides)
       no plate, and some image the API could not read         -> manual     (a person checks)
       no plate in any image, every image read                 -> discard
  2. its result is saved to Folder / Image, which the Folders and Overview pages show.

This replaces the placeholder routing. With 4 OCR engines later (step 4), only `decide()`
changes: it will count how many engines agree instead of looking at one confidence.
"""
import logging
from collections import Counter

from django.db import transaction
from django.utils import timezone
from pipeline.config import DEFAULT_STAGE_SETTINGS
from pipeline.direction import check_direction
from pipeline.tracing import traced

from . import stage_queue
from .models import Folder, Image, IntakeFolder, Route, WrongDirection

logger = logging.getLogger(__name__)

# The decision looks only at the PLATE confidence (the API's "plate_conf"), never its general "confidance".
def _thresholds(cfg: dict) -> tuple[float, float, float]:
    """The three cut-off points (trip, LLM, manual). cfg is the OCR stage's settings; a limit it
    doesn't have comes from pipeline.config.DEFAULT_STAGE_SETTINGS, the one place they are written."""
    limits = {**DEFAULT_STAGE_SETTINGS["ocr"], **{k: v for k, v in cfg.items() if v is not None}}
    return (limits["trip_if_confidence_at_least"], limits["llm_if_confidence_at_least"],
            limits["manual_if_confidence_at_least"])


def decide(images, cfg: dict, name: str = "") -> tuple[str, str, object]:
    """(next line, reason, best image or None) for a folder's finished images.
    `name` (the folder's name) is only used in the log lines."""
    to, reason, best = _decide(images, cfg)
    trip_at, llm_at, manual_at = _thresholds(cfg)
    for i in images:                       # every value the decision was made from
        logger.info("decide folder=%s image=%s stage=%s code=%s number=%s city=%s confidence=%s api_tries=%s error=%s",
                    name or "-", getattr(i, "file_name", "-"), i.stage, getattr(i, "plate_code", "") or "-",
                    getattr(i, "plate_number", "") or "-", getattr(i, "plate_city", "") or "-", i.confidence,
                    getattr(i, "api_attempts", None), (getattr(i, "last_error", "") or "-")[:200])
    read = [i for i in images if i.stage == "read"]
    with_plate = [i for i in read if i.plate]
    logger.info("decide folder=%s images=%d read=%d with_plate=%d best=%s best_confidence=%s agree=%d "
                "trip_at=%s llm_at=%s manual_at=%s -> %s (%s)",
                name or "-", len(images), len(read), len(with_plate), best.plate if best else "-",
                best.confidence if best else None,
                sum(1 for i in with_plate if best and i.plate == best.plate),
                trip_at, llm_at, manual_at, to, reason)
    return to, reason, best


@traced
def _decide(images, cfg: dict) -> tuple[str, str, object]:
    read = [i for i in images if i.stage == "read"]
    if not read:
        return "manual", "No image could be read by the OCR API", None
    with_plate = [i for i in read if i.plate]
    failed = [i for i in images if i.stage == "failed"]
    if not with_plate and failed:          # an image the API could not answer may hold the plate: a person checks
        return ("manual", f"No plate found in {len(read)} image(s), and {len(failed)} image(s) "
                          f"could not be read by the OCR API", None)
    if not with_plate:
        return "discard", f"No plate found in {len(read)} image(s)", None
    best = max(with_plate, key=lambda i: i.confidence or 0)
    conf = best.confidence or 0
    trip_at, llm_at, manual_at = _thresholds(cfg)
    if conf >= trip_at:
        return "needs_trip", f"{best.plate} read with plate confidence {conf:.2f} (at least {trip_at})", best
    if conf >= llm_at:
        return "needs_llm", f"Best read {best.plate} has plate confidence {conf:.2f}, between {llm_at} and {trip_at}", best
    if conf >= manual_at:
        return "manual", f"Best read {best.plate} has plate confidence {conf:.2f}, between {manual_at} and {llm_at}", best
    return "discard", f"Best read {best.plate} has plate confidence {conf:.2f}, below {manual_at}", best


def wrong_direction_reason(folder: IntakeFolder, expected: str, ocr_reason: str) -> str:
    """The text shown for a folder stopped by the direction check. What OCR had decided stays readable."""
    gate = "an exit" if folder.is_exit else "an entry"
    return f'Wrong direction: "{folder.direction}" at {gate} gate (right there: {expected}). OCR: {ocr_reason}'


@traced
def finish_folder(folder: IntakeFolder, cfg: dict) -> bool:
    """Routes the folder and saves its result, exactly once (False if another bot already did)."""
    images = list(folder.images.all())
    to, reason, best = decide(images, cfg, folder.name)
    if to == "needs_llm" and not stage_queue.is_enabled("llm"):     # LLM switched off: a person looks at it
        to, reason = stage_queue.LLM_OFF_GOES_TO, f"{stage_queue.LLM_OFF_REASON}. {reason}"
    # The direction check comes first: a car that drove the wrong way for its gate stops here,
    # whatever OCR read. Only folders whose .json file has a direction are checked.
    verdict, expected = check_direction(folder.direction, folder.is_exit)
    if verdict is False:
        to, reason = "wrong_direction", wrong_direction_reason(folder, expected, reason)
    with transaction.atomic():
        if not stage_queue.route_folder(folder, to, reason):
            logger.debug("decide folder=%s: another bot already routed it, nothing saved", folder.name)
            return False
        if to == "wrong_direction":
            WrongDirection.objects.update_or_create(folder=folder, defaults={      # again after a retried image
                "accuracy": folder.accuracy, "direction": folder.direction, "is_exit": folder.is_exit,
                "expected": expected[:100], "came_from": reason[:255], "created_at": timezone.now(),
                "plate_number": best.plate_number if best else "", "plate_code": best.plate_code if best else "",
                "plate_city": best.plate_city if best else "", "confidence": best.confidence if best else None})
        else:
            WrongDirection.objects.filter(folder=folder).delete()                  # decided again, now right
        IntakeFolder.objects.filter(pk=folder.pk).update(
            plate_number=best.plate_number if best else "", plate_code=best.plate_code if best else "",
            plate_city=best.plate_city if best else "",
            confidence=best.confidence if best else None, read_at=timezone.now(),
            ocr_route=stage_queue.OCR_ROUTES.get(to, ""))
        save_result(folder, images, reason, discarded=to == "discard")
    if to == "needs_llm":                # LLM in Kafka mode: ask now (does nothing in PostgreSQL mode)
        from .kafka_bridge import publish_llm_safely
        publish_llm_safely([folder.id])
    elif to == "manual":                 # a person must look: save the manual entry row and announce it
        from .manual_entries import open_and_publish_safely
        open_and_publish_safely([folder.id])
    elif to == "needs_trip":             # OCR was sure: save the trip row and announce it
        from .trips import open_and_publish_safely as open_trip
        open_trip([folder.id])
    from .verification_log import open_safely as record_decision     # the verification server's record
    record_decision([folder.id])                                      # (switched off: does nothing)
    return True


@traced
def save_result(folder: IntakeFolder, images, reason: str, discarded: bool = False) -> Folder:
    """Writes (or rewrites, when a folder is processed again) its row on the Folders page."""
    Folder.objects.filter(path=folder.path).delete()          # its images go with it
    readers = Counter(i.read_by for i in images if i.read_by)
    result = Folder.objects.create(path=folder.path, name=folder.name, reason=reason,
                                   processed_by=", ".join(name for name, _ in readers.most_common()))
    Image.objects.bulk_create([
        Image(folder=result, path=i.path, file_name=i.file_name, sha256=i.sha256, is_duplicate=i.is_duplicate,
              plate_number=i.plate_number, plate_code=i.plate_code, plate_city=i.plate_city,
              confidence=i.confidence, final_score=i.confidence, api_response=i.api_response,
              api_error=i.last_error if i.stage == "failed" else "", duration_ms=i.duration_ms,
              api_attempts=i.api_attempts)
        for i in images])
    best = result.images.exclude(plate_number="").order_by("-confidence").first()
    answered = any(i.stage == "read" for i in images)
    result.route = Route.DISCARDED if discarded else Route.PROCESSED if answered else Route.FAILED
    if best:
        result.final_plate, result.final_score, result.best_image = best.plate[:20], best.confidence, best
    result.save()
    logger.info("result saved folder=%s route=%s final_plate=%s final_score=%s images=%d read_by=%s",
                folder.name, result.route, result.final_plate or "-", result.final_score, len(images),
                result.processed_by or "-")
    return result
