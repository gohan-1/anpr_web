"""
What each stage actually DOES to one item.

A handler receives a small dict describing one item (never a database object, so it's
safe to run in threads or as a Prefect task) and returns an Outcome. The bot then saves
the outcome to the database. Handlers never touch the database themselves.

OCR is REAL: it sends the image to the OCR API (settings.yaml "api:"; mock: true gives
fake answers) with the bot's own account and rate limit. The other stages are still
PLACEHOLDERS that wait a little and pass the item on, until their services exist:
    preprocess -> preprocessing service    llm -> LLM service    trip -> trip service

`ctx` is the bot's private context (API account, rate limiter, settings). It is never
sent to Prefect or stored anywhere: it only lives in the bot's memory.
"""
from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from pipeline.tracing import traced


logger = logging.getLogger(__name__)


@dataclass
class Outcome:
    id: int
    ok: bool
    to: str | None = None          # the line it goes to next (None = the stage's usual next line)
    fields: dict = field(default_factory=dict)   # extra columns to save, e.g. cleaned_path
    error: str = ""
    calls: list = field(default_factory=list)    # OCR API calls made for this item (saved as OcrCall rows)


@dataclass
class BotContext:
    """What a bot's handlers need besides the item: kept in memory only."""
    name: str
    api_cfg: dict = field(default_factory=dict)
    credentials: tuple | None = None        # (username, password) for the stage's outside service
    limiter: object = None                  # RateLimiter shared by the bot's threads


CONTEXTS: dict[str, BotContext] = {}        # bot name -> context, for Prefect tasks in this process


def payload_of(level: str, item) -> dict:
    """The plain data a handler needs about one item."""
    if level == "image":
        return {"id": item.id, "path": item.path, "cleaned_path": item.cleaned_path,
                "folder_id": item.folder_id, "file_name": item.file_name}
    return {"id": item.id, "name": item.name, "path": item.path}


def _pretend(cfg: dict) -> None:
    time.sleep(cfg.get("placeholder_seconds", 0))
    if random.random() < cfg.get("placeholder_fail_rate", 0):      # only used in tests
        raise RuntimeError("Simulated failure")


# ---------------------------------------------------------------- placeholders
@traced
def preprocess(item: dict, cfg: dict, ctx: BotContext | None = None) -> Outcome:
    _pretend(cfg)
    # step 3: send the image to the preprocessing service, store the cleaned copy's path
    logger.debug("preprocess image=%s id=%s folder_id=%s -> cleaned (placeholder: the original is used)",
                 item.get("file_name"), item["id"], item.get("folder_id"))
    return Outcome(item["id"], True, "cleaned", {"cleaned_path": item["path"]})


@traced
def ocr(item: dict, cfg: dict, ctx: BotContext | None = None) -> Outcome:
    """Sends the (cleaned) image to the OCR API, timed, with retries and the bot's rate limit.
    An API that still fails after its retries is a FAILED try: the item goes back to the OCR
    line, and after max_attempts it is marked failed (retry it from the Pipeline page)."""
    from pipeline import api_calls
    from pipeline.processor import ocr_image
    ctx = ctx or BotContext("test")
    if random.random() < cfg.get("placeholder_fail_rate", 0):     # only used in tests
        raise RuntimeError("Simulated failure")
    api_calls.start()                      # this thread's notebook: every API call for this image
    try:
        result = ocr_image(Path(item["cleaned_path"] or item["path"]), ctx.api_cfg, ctx.credentials, ctx.limiter)
    finally:
        calls = api_calls.collect()
    seconds = result.seconds or 0
    if result.error:
        logger.warning("ocr image=%s id=%s folder_id=%s bot=%s FAILED api_tries=%s seconds=%.2f error=%s",
                       item.get("file_name"), item["id"], item.get("folder_id"), ctx.name, result.attempts,
                       seconds, result.error)
        return Outcome(item["id"], False, error=result.error, calls=calls)
    logger.info("ocr image=%s id=%s folder_id=%s bot=%s -> code=%s number=%s city=%s confidence=%s "
                "api_tries=%s seconds=%.2f",
                item.get("file_name"), item["id"], item.get("folder_id"), ctx.name, result.plate_code or "-",
                result.plate_number or "-", result.plate_city or "-", result.confidence, result.attempts, seconds)
    return Outcome(item["id"], True, "read", calls=calls, fields={
        "plate_number": result.plate_number, "plate_code": result.plate_code, "plate_city": result.plate_city,
        "confidence": result.confidence, "api_response": result.raw,
        "read_by": ctx.name, "duration_ms": round(result.seconds * 1000) if result.seconds is not None else None,
        "api_attempts": result.attempts or None})


@traced
def llm(item: dict, cfg: dict, ctx: BotContext | None = None) -> Outcome:
    _pretend(cfg)
    # step 5: ask the LLM service; for now 4 in 5 folders become confident, 1 goes to a person
    confident = item["id"] % 5 != 0
    to = "needs_trip" if confident else "manual"
    logger.info("llm folder=%s id=%s -> %s (placeholder rule: id %% 5 != 0 is confident)", item.get("name"), item["id"], to)
    return Outcome(item["id"], True, to)


@traced
def trip(item: dict, cfg: dict, ctx: BotContext | None = None) -> Outcome:
    _pretend(cfg)
    # step 6: create the trip through the trip service
    logger.info("trip folder=%s id=%s -> done (placeholder: no trip service yet)", item.get("name"), item["id"])
    return Outcome(item["id"], True, "done")


HANDLERS = {"preprocess": preprocess, "ocr": ocr, "llm": llm, "trip": trip}
