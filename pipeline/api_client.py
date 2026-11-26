"""
Plate-recognition API client.

ADAPT `parse_response` to your API's real JSON shape. Everything else in the
project only ever sees {"plate_number", "plate_code", "plate_city", "confidence", "raw"}.

Every real call is also NOTED in the calling thread's notebook (pipeline/api_calls.py):
successful, error answer, or no answer at all. The bot saves the notes as OcrCall rows
after each batch, so results can be checked and compared later in the admin.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import time
from pathlib import Path

import httpx

from pipeline import api_calls
from pipeline.image_encoding import image_to_base64
from pipeline.tracing import traced

logger = logging.getLogger(__name__)

NO_PLATE = {"plate_number": "", "plate_code": "", "plate_city": "", "confidence": None}


def _confidence(value) -> float | None:
    """A confidence as 0..1 (the API sends 0-100)."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value / 100 if value > 1 else value


def _plate_confidence(plate: dict) -> float | None:
    """The plate's own confidence ("plate_conf"), 0..1. Never the API's general "confidance"."""
    return _confidence(plate.get("plate_conf"))


@traced
def parse_response(data: dict) -> dict:
    """Turn the API's JSON into {"plate_number", "plate_code", "plate_city", "confidence" 0..1}.
    Edit this if the API changes.

    The real API:  {"plate_": [{"text": "87728", "category": "R", "cityName": "Dubai", "plate_conf": 82,
                                "confidance": 94, ...}]}
    The confidence used everywhere is "plate_conf" (how sure the API is of the plate itself).
    The API's general "confidance" is never used: a plate without plate_conf has no confidence.
    The mock:      {"results": [{"plate": "MH12AB1234", "score": 0.93}]}
    Several plates in one image: the one the API is most sure of. None: every value empty.
    """
    if not isinstance(data, dict):
        return dict(NO_PLATE)
    plates = [p for p in data.get("plate_") or [] if isinstance(p, dict) and p.get("text")]
    if plates:
        best = max(plates, key=lambda p: _plate_confidence(p) or 0)
        return {"plate_number": str(best.get("text") or "").strip(),
                "plate_code": str(best.get("category") or "").strip(),
                "plate_city": str(best.get("cityName") or "").strip(),
                "confidence": _plate_confidence(best)}
    results = [r for r in data.get("results") or [] if isinstance(r, dict) and r.get("plate")]
    if results:
        best = max(results, key=lambda r: r.get("score") or 0)
        return {**NO_PLATE, "plate_number": str(best["plate"]), "confidence": _confidence(best.get("score"))}
    return dict(NO_PLATE)


def _note(path, data, **call) -> None:
    """Adds one call to this thread's notebook (pipeline/api_calls.py). The bot saves the
    notes as OcrCall rows after the batch. `data` is the API's answer, or None if none came."""
    api_calls.add(image_path=str(path), raw_response=data, **call)


@traced
def recognize(path: Path, cfg: dict, credentials: tuple[str, str] | None = None) -> dict:
    """Send one image. Raises on network/HTTP errors so the caller can retry.

    credentials: (username, password) of the bot's own API account. When given, it's
    sent as HTTP Basic auth. ADAPT this if your API logs in differently (e.g. a token).
    """
    if cfg.get("mock"):
        time.sleep(cfg.get("mock_latency_seconds", 0))
        return _mock_response(path)

    token = os.environ.get("OCR_API_KEY") or cfg.get("api_key")
    if not token:
        raise RuntimeError("OCR_API_KEY is not set: put it in envs/.env.ocr (or envs/.env.local)")

    image = image_to_base64(str(path), data_uri=cfg.get("send_as_data_uri", False))
    body = {"base64": image, "token": token, **cfg.get("extra_fields", {})}
    auth = httpx.BasicAuth(*credentials) if credentials else None
    name = Path(path).name
    common = {"engine": cfg.get("engine", "default"), "url": cfg["url"], "request_bytes": len(image)}

    started = time.monotonic()
    try:
        resp = httpx.post(cfg["url"], json=body, auth=auth, timeout=cfg["timeout_seconds"])
    except httpx.HTTPError as exc:                       # no answer at all: timeout, connection refused...
        took = time.monotonic() - started
        logger.warning("api call image=%s NO ANSWER seconds=%.2f timeout=%ss url=%s error=%s: %s",
                       name, took, cfg["timeout_seconds"], cfg["url"], type(exc).__name__, exc)
        _note(path, None, **common, status_code=None, ok=False, duration_ms=int(took * 1000),
              **NO_PLATE, error=f"{type(exc).__name__}: {exc}")
        raise
    took = time.monotonic() - started

    try:
        data = resp.json()
    except ValueError:                                   # the answer isn't JSON
        data = {"text": resp.text}

    if resp.is_error:
        # show the API's own explanation before raising (raise_for_status alone hides it)
        logger.warning("api call image=%s status=%s seconds=%.2f answer=%s", name, resp.status_code, took, resp.text[:1000])
        _note(path, data, **common, status_code=resp.status_code, ok=False, duration_ms=int(took * 1000),
              **NO_PLATE, error=f"HTTP {resp.status_code}")
        resp.raise_for_status()

    read = parse_response(data)
    logger.info("api call image=%s status=%s seconds=%.2f request_bytes=%d -> code=%s number=%s city=%s confidence=%s",
                name, resp.status_code, took, len(image), read["plate_code"] or "-", read["plate_number"] or "-",
                read["plate_city"] or "-", read["confidence"])
    logger.debug("api answer image=%s: %s", name, json.dumps(api_calls.trim(data), ensure_ascii=False)[:4000])
    _note(path, data, **common, status_code=resp.status_code, ok=True, duration_ms=int(took * 1000),
          **read, error="")
    return {**read, "raw": data}


def _mock_response(path: Path) -> dict:
    """Deterministic fake result per file, so local runs are repeatable."""
    seed = int(hashlib.md5(Path(path).name.encode()).hexdigest(), 16)
    rng = random.Random(seed)
    if rng.random() < 0.1:
        data = {"results": []}
    else:
        plate = f"MH12AB{rng.randint(1000, 1003)}"
        data = {"results": [{"plate": plate, "score": round(rng.uniform(0.5, 0.99), 3)}]}
    return {**parse_response(data), "raw": data}