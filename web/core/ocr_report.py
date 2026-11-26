"""
The OCR report: how fast the OCR API answers, how often it fails and why, and what that
means for tuning the OCR bots (OCR report page).

Everything is worked out from the OcrCall rows: every single call to the API is kept there,
with its duration, its HTTP status and its error. `called_at` is the moment the answer (or
the error) came back, so a call ran from `called_at - duration_ms` to `called_at`.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta

from django.utils import timezone

from . import stage_queue
from .models import Bot, IntakeImage, OcrCall

MAX_CALLS = 300_000                     # newest calls looked at, so a huge table stays fast
BUCKET_MINUTES = (1, 2, 5, 10, 15, 30, 60)
LATENCY_BINS = [(0, 500, "under 0.5 s"), (500, 1000, "0.5–1 s"), (1000, 2000, "1–2 s"), (2000, 3000, "2–3 s"),
                (3000, 4000, "3–4 s"), (4000, 5000, "4–5 s"), (5000, 7000, "5–7 s"), (7000, 10000, "7–10 s"),
                (10000, None, "over 10 s")]
# average number of calls running at once in a minute: from, up to (not included), label
LOAD_LEVELS = [(0, 1, "under 1"), (1, 3, "1–2"), (3, 5, "3–4"), (5, 7, "5–6"), (7, 9, "7–8"), (9, 13, "9–12"),
               (13, 17, "13–16"), (17, None, "17+")]
ENOUGH_CALLS = 30                       # a load level with fewer calls says too little to judge


def _percentile(sorted_values: list, share: float):
    if not sorted_values:
        return None
    return sorted_values[min(len(sorted_values) - 1, int(len(sorted_values) * share))]


def _rate(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def _reason(error: str, status, raw) -> str:
    """A failed call's reason in a few words: the HTTP status and what the API itself said."""
    if status is None:
        return (error.split(":")[0] or "No answer").strip()[:60]          # e.g. ConnectTimeout
    said = raw.get("message") if isinstance(raw, dict) else None
    return f"HTTP {status}" + (f": {str(said)[:80]}" if said else "")


def report(minutes: int = 180) -> dict:
    now = timezone.now()
    since = now - timedelta(minutes=minutes)
    rows = list(OcrCall.objects.filter(called_at__gte=since).order_by("-called_at").values_list(
        "called_at", "duration_ms", "ok", "status_code", "bot", "plate_number", "error", "raw_response__message"
    )[:MAX_CALLS])
    rows.reverse()                                                        # oldest first
    calls = [{"end": at, "start": at - timedelta(milliseconds=ms or 0), "ms": ms, "ok": ok, "status": status,
              "bot": bot, "plate": plate, "error": error, "said": said}
             for at, ms, ok, status, bot, plate, error, said in rows]

    good = sorted(c["ms"] for c in calls if c["ok"] and c["ms"] is not None)
    bad = sorted(c["ms"] for c in calls if not c["ok"] and c["ms"] is not None)
    failed = sum(1 for c in calls if not c["ok"])
    active_minutes = len({c["end"].replace(second=0, microsecond=0) for c in calls})
    images = dict(stage_queue.line_stats()["images"])
    summary = {
        "calls": len(calls), "ok": len(calls) - failed, "failed": failed, "failure_rate": _rate(failed, len(calls)),
        "no_answer": sum(1 for c in calls if c["status"] is None and not c["ok"]),
        "no_plate": sum(1 for c in calls if c["ok"] and not c["plate"]),
        "p50_ms": _percentile(good, 0.5), "p95_ms": _percentile(good, 0.95), "max_ms": good[-1] if good else None,
        "failed_p50_ms": _percentile(bad, 0.5),
        "active_minutes": active_minutes,
        "ok_per_minute": round((len(calls) - failed) / active_minutes, 1) if active_minutes else 0.0,
        "images_waiting": images.get("cleaned", 0), "images_in_work": images.get("ocr_running", 0),
        "images_read": images.get("read", 0), "images_failed": IntakeImage.objects.filter(
            stage="failed", failed_in="ocr").count(),
    }

    load = _by_load(calls)
    bots = _per_bot(calls, active_minutes)
    cfg = stage_queue.settings_of("ocr")
    from pipeline.config import load_config
    api = load_config().get("api", {})
    running = [b for b in bots if b["running"]]
    settings = {"bots_running": len(running), "parallel": cfg.get("parallel"), "batch_size": cfg.get("batch_size"),
                "max_attempts": cfg.get("max_attempts"), "timeout_seconds": api.get("timeout_seconds"),
                "retries": api.get("retries"),
                "calls_at_once_possible": len(running) * (cfg.get("parallel") or 0)}
    return {"now": now, "minutes": minutes, "summary": summary, "series": _over_time(calls, since, now, minutes),
            "latency": _latency_bins(calls), "errors": _errors(calls), "load": load, "bots": bots,
            "settings": settings, "advice": _advice(summary, load, _errors(calls), settings)}


def _over_time(calls, since, now, minutes: int) -> dict:
    size = next((m for m in BUCKET_MINUTES if minutes / m <= 48), 60)
    start = since.replace(second=0, microsecond=0)
    start -= timedelta(minutes=start.minute % size)
    slots = defaultdict(lambda: {"ok": 0, "failed": 0, "ms": []})
    for c in calls:
        slot = slots[int((c["end"] - start).total_seconds() // (size * 60))]
        slot["ok" if c["ok"] else "failed"] += 1
        if c["ok"] and c["ms"] is not None:
            slot["ms"].append(c["ms"])
    points = []
    for i in range(int((now - start).total_seconds() // (size * 60)) + 1):
        slot = slots.get(i) or {"ok": 0, "failed": 0, "ms": []}
        ms = sorted(slot["ms"])
        total = slot["ok"] + slot["failed"]
        points.append({"t": start + timedelta(minutes=i * size), "ok": slot["ok"], "failed": slot["failed"],
                       "failure_rate": _rate(slot["failed"], total) if total else None,
                       "p50_ms": _percentile(ms, 0.5), "p95_ms": _percentile(ms, 0.95)})
    return {"bucket_minutes": size, "points": points}


def _latency_bins(calls) -> list[dict]:
    out = [{"label": label, "ok": 0, "failed": 0} for _, _, label in LATENCY_BINS]
    for c in calls:
        if c["ms"] is None:
            continue
        for i, (low, high, _) in enumerate(LATENCY_BINS):
            if c["ms"] >= low and (high is None or c["ms"] < high):
                out[i]["ok" if c["ok"] else "failed"] += 1
                break
    return out


def _errors(calls) -> list[dict]:
    reasons = Counter(_reason(c["error"], c["status"], {"message": c["said"]}) for c in calls if not c["ok"])
    total = sum(reasons.values())
    return [{"reason": reason, "count": n, "share": _rate(n, total)} for reason, n in reasons.most_common(8)]


def _by_load(calls) -> list[dict]:
    """Failure rate and speed by how many calls ran at the same time. This is the tuning
    picture: it shows from which load the API starts to fail or slow down.

    Measured per minute, not modelled: a minute's load is the total time its calls ran,
    divided by 60 s (120 s of calls in one minute = 2 calls running at once on average).
    Minutes with the same load are put together; "good per minute" is their real average."""
    minutes = defaultdict(lambda: {"calls": 0, "failed": 0, "ms": [], "busy_ms": 0})
    for c in calls:
        minute = minutes[c["end"].replace(second=0, microsecond=0)]
        minute["calls"] += 1
        minute["failed"] += not c["ok"]
        minute["busy_ms"] += c["ms"] or 0
        if c["ok"] and c["ms"] is not None:
            minute["ms"].append(c["ms"])
    levels = [{"low": low, "high": high, "label": label, "minutes": 0, "calls": 0, "failed": 0, "ms": []}
              for low, high, label in LOAD_LEVELS]
    for minute in minutes.values():
        at_once = minute["busy_ms"] / 60_000
        level = next(lv for lv in levels if at_once >= lv["low"] and (lv["high"] is None or at_once < lv["high"]))
        level["minutes"] += 1
        level["calls"] += minute["calls"]
        level["failed"] += minute["failed"]
        level["ms"] += minute["ms"]
    out = []
    for lv in levels:
        if not lv["calls"]:
            continue
        ms = sorted(lv["ms"])
        out.append({"label": lv["label"], "minutes": lv["minutes"], "calls": lv["calls"], "failed": lv["failed"],
                    "failure_rate": _rate(lv["failed"], lv["calls"]), "p50_ms": _percentile(ms, 0.5),
                    "good_per_minute": round((lv["calls"] - lv["failed"]) / lv["minutes"], 1),
                    "top": lv["high"] - 1 if lv["high"] else lv["low"], "enough": lv["calls"] >= ENOUGH_CALLS})
    return out


def _per_bot(calls, active_minutes: int) -> list[dict]:
    known = {b["name"]: b for b in Bot.objects.filter(stage="ocr").values("name", "state", "rate_limit")}
    per = defaultdict(lambda: {"calls": 0, "failed": 0, "ms": []})
    for c in calls:
        row = per[c["bot"] or "(unknown)"]
        row["calls"] += 1
        row["failed"] += not c["ok"]
        if c["ok"] and c["ms"] is not None:
            row["ms"].append(c["ms"])
    out = []
    for name in sorted(set(per) | set(known)):
        row, bot = per.get(name, {"calls": 0, "failed": 0, "ms": []}), known.get(name)
        ms = sorted(row["ms"])
        out.append({"name": name, "running": bool(bot and bot["state"] == Bot.State.RUNNING),
                    "rate_limit": bot["rate_limit"] if bot else None, "calls": row["calls"], "failed": row["failed"],
                    "failure_rate": _rate(row["failed"], row["calls"]), "p50_ms": _percentile(ms, 0.5),
                    "p95_ms": _percentile(ms, 0.95),
                    "good_per_minute": round((row["calls"] - row["failed"]) / active_minutes, 1) if active_minutes else 0.0})
    return out


def _advice(summary: dict, load: list[dict], errors: list[dict], settings: dict) -> list[dict]:
    """What the numbers say about tuning, as short notes: level good / warn / bad."""
    notes = []
    if summary["calls"] < ENOUGH_CALLS:
        return [{"level": "warn", "title": "Too few calls to judge",
                 "text": f"Only {summary['calls']} call(s) in this period. Pick a longer period, or let the OCR bots run first."}]
    percent = lambda v: f"{round(v * 100)}%"                                  # noqa: E731
    fail = summary["failure_rate"]
    main = errors[0] if errors else None
    if fail >= 0.2:
        notes.append({"level": "bad", "title": f"{percent(fail)} of the calls fail",
                      "text": f"Main reason: {main['reason']} ({percent(main['share'])} of the failures). "
                              "Each failed call is tried again, so the bots spend much of their time on calls that "
                              "give nothing. Adding bots now would add more failed calls, not more plates."})
    elif fail >= 0.05:
        notes.append({"level": "warn", "title": f"{percent(fail)} of the calls fail",
                      "text": f"Main reason: {main['reason']}. Watch this before adding bots."})
    else:
        notes.append({"level": "good", "title": f"Only {percent(fail)} of the calls fail",
                      "text": "The API answers reliably at the current load."})

    judged = [lv for lv in load if lv["enough"]]
    if len(judged) >= 2:
        light, heavy = judged[0], judged[-1]
        best = max(judged, key=lambda lv: lv["good_per_minute"])
        rises = heavy["failure_rate"] - light["failure_rate"]
        slower = (heavy["p50_ms"] or 0) / (light["p50_ms"] or 1)
        if rises >= 0.1:
            notes.append({"level": "bad", "title": "More calls at once means more failures",
                          "text": f"With {light['label']} calls at once {percent(light['failure_rate'])} fail; with "
                                  f"{heavy['label']} at once {percent(heavy['failure_rate'])} fail. The API can't keep up "
                                  "with the load the bots put on it."})
        elif slower >= 1.5:
            notes.append({"level": "warn", "title": "The API gets slower under load",
                          "text": f"A good answer takes {light['p50_ms']} ms with {light['label']} calls at once and "
                                  f"{heavy['p50_ms']} ms with {heavy['label']}. More bots give less and less extra speed."})
        else:
            notes.append({"level": "good", "title": "Load does not hurt the API yet",
                          "text": f"Failures and speed are about the same from {light['label']} to {heavy['label']} "
                                  "calls at once, so there is room to try more."})
        possible = settings["calls_at_once_possible"]
        target = best["top"]
        if best is not heavy and (rises >= 0.1 or slower >= 1.5):
            notes.append({"level": "warn", "title": f"Best measured load: {best['label']} calls at once",
                          "text": f"Minutes with that load gave {best['good_per_minute']} good answers a minute on "
                                  f"average, the most of all levels. Now up to {possible} calls can run at once ({settings['bots_running']} bots × "
                                  f"{settings['parallel']} in parallel). Try bots × parallel of about {target}: fewer bots, "
                                  "or a lower \"Items at the same time\" on the Pipeline page."})
        elif best is heavy and fail < 0.05:
            notes.append({"level": "good", "title": "You can try adding a bot",
                          "text": f"The highest load measured ({heavy['label']} calls at once) was also the fastest "
                                  f"({heavy['good_per_minute']} good answers a minute). Add ONE bot, wait 10 minutes, "
                                  "and look at this page again: stop adding when failures or the answer time go up."})
    else:
        notes.append({"level": "warn", "title": "Not enough different load levels yet",
                      "text": "To see how the API reacts to load, run for a while with fewer bots and then with more."})

    if summary["images_waiting"] and summary["ok_per_minute"]:
        hours = summary["images_waiting"] / summary["ok_per_minute"] / 60
        notes.append({"level": "warn" if hours > 2 else "good",
                      "title": f"{summary['images_waiting']:,} images wait for OCR",
                      "text": f"At the speed of this period ({summary['ok_per_minute']} good answers a minute) that is "
                              f"about {hours:.1f} hours of work."})
    return notes
