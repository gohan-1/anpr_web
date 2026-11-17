"""
A per-thread notebook of API calls, so they can be saved to the database.

OCR calls run in worker threads, and worker threads don't write to the database
(only the bot's main thread does, after each batch). So:

    api_calls.start()          the bot opens a fresh notebook before handling one image
    ... recognize() ...        every API call adds a note: status, time, plate, response, error
    calls = api_calls.collect()   the bot takes the notes when the image is done
                               -> saved as OcrCall rows together with the batch

Each thread has its OWN notebook (threading.local), so parallel images never mix notes.
If nobody called start() (e.g. a quick test script), notes are simply not kept.
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone

MAX_STRING = 2000          # longer text in a response is cut (e.g. an image sent back), noting its length

_local = threading.local()


def start() -> None:
    _local.calls = []


def add(**call) -> None:
    calls = getattr(_local, "calls", None)
    if calls is not None:
        call.setdefault("called_at", datetime.now(timezone.utc))
        if "raw_response" in call:
            call["full_response"] = call["raw_response"]          # complete, for the JSON file
            call["raw_response"] = trim(call["raw_response"])     # trimmed, for the database
        calls.append(call)


def collect() -> list[dict]:
    calls = getattr(_local, "calls", None) or []
    _local.calls = None
    return calls


def trim(value):
    """Cuts very long strings anywhere in a response, so a stored response stays small."""
    if isinstance(value, str) and len(value) > MAX_STRING:
        return value[:MAX_STRING] + f"...[cut: {len(value)} characters]"
    if isinstance(value, dict):
        return {k: trim(v) for k, v in value.items()}
    if isinstance(value, list):
        return [trim(v) for v in value]
    return value
