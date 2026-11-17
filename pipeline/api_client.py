"""
Plate-recognition API client.

ADAPT `parse_response` to your API's real JSON shape. Everything else in the
project only ever sees {"plate", "confidence", "raw"}.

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

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

def parse_response(data: dict) -> tuple[str | None, float | None]:
    """Turn the API's JSON into (plate, confidence 0..1). Edit this for your API.

    Example shape assumed: {"results": [{"plate": "MH12AB1234", "score": 0.93}, ...]}
    """
    results = data.get("results") or []
    if not results:
        return None, None
    best = max(results, key=lambda r: r.get("score", 0))
    conf = best.get("score")
    if conf is not None and conf > 1:      # some APIs return 0-100
        conf = conf / 100
    return best.get("plate"), conf


def _note(path, data, **call) -> None:
    """Adds one call to this thread's notebook (pipeline/api_calls.py). The bot saves the
    notes as OcrCall rows after the batch. `data` is the API's answer, or None if none came."""
    answer = data if isinstance(data, dict) else {}
    api_calls.add(image_path=str(path), raw_response=data,
                  plate_number=str(answer.get("plate_number") or ""), plate_code=str(answer.get("plate_code") or ""),
                  plate_city=str(answer.get("plate_city") or ""), **call)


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
        logger.warning("OCR API no answer for %s after %.2fs: %s: %s", name, took, type(exc).__name__, exc)
        _note(path, None, **common, status_code=None, ok=False, duration_ms=int(took * 1000),
              plate="", confidence=None, error=f"{type(exc).__name__}: {exc}")
        raise
    took = time.monotonic() - started

    try:
        data = resp.json()
    except ValueError:                                   # the answer isn't JSON
        data = {"text": resp.text}

    if resp.is_error:
        # show the API's own explanation before raising (raise_for_status alone hides it)
        logger.warning("OCR API %s for %s in %.2fs: %s", resp.status_code, name, took, resp.text[:1000])
        _note(path, data, **common, status_code=resp.status_code, ok=False, duration_ms=int(took * 1000),
              plate="", confidence=None, error=f"HTTP {resp.status_code}")
        resp.raise_for_status()

    plate, conf = parse_response(data)
    logger.info("OCR API %s for %s in %.2fs -> plate=%s confidence=%s | response: %s",
                resp.status_code, name, took, plate, conf, json.dumps(data, ensure_ascii=False)[:2000])
    _note(path, data, **common, status_code=resp.status_code, ok=True, duration_ms=int(took * 1000),
          plate=plate or "", confidence=conf, error="")
    return {"plate": plate, "confidence": conf, "raw": data}


def _mock_response(path: Path) -> dict:
    """Deterministic fake result per file, so local runs are repeatable."""
    seed = int(hashlib.md5(Path(path).name.encode()).hexdigest(), 16)
    rng = random.Random(seed)
    if rng.random() < 0.1:
        data = {"results": []}
    else:
        plate = f"MH12AB{rng.randint(1000, 1003)}"
        data = {"results": [{"plate": plate, "score": round(rng.uniform(0.5, 0.99), 3)}]}
    plate, conf = parse_response(data)
    return {"plate": plate, "confidence": conf, "raw": data}