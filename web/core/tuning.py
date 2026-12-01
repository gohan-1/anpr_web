"""
The Tuning page: how many bots each stage has, how fast it works, which stage holds the line
up, and test runs to compare settings.

    overview(minutes)     every stage: bots, settings, waiting, speed, failures, verdict
    start_run / stop_run  a test run: write down the stage's settings now, measure until the end
    runs()                every test run with its result, the best one of each stage marked
    best_setting()        from the test runs: the best setting of a stage, its limit, what to test next

Nothing is measured specially for this page. It reads what the bots already record:
  StageMinute   items each stage finished / failed, per minute   (every stage)
  OcrCall       every single call to the OCR API                 (OCR only: exact, with answer times)
"""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from django.db.models import Sum
from django.utils import timezone

from pipeline.config import reader_mode, stage_mode
from pipeline.stages import BOT_STAGES, STAGE_LABELS, STAGES

from . import stage_queue
from .models import Bot, IntakeFolder, IntakeImage, OcrCall, StageMinute, TuningRun

UNITS = {"reader": "folders", "preprocess": "images", "ocr": "images", "llm": "folders", "trip": "folders"}
BUCKET_MINUTES = (1, 2, 5, 10, 15, 30, 60)
BEHIND_AFTER_MINUTES = 10        # a line that needs longer than this to empty is "behind"
MANY_FAILURES = 0.2              # from this share of failures, more bots do not help
ENOUGH_ITEMS = 30                # a run with fewer finished items says too little to compare
ENOUGH_MINUTES = 3
RUN_MINUTES = (5, 10, 15, 30, 60)


def _rate(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def _percentile(sorted_values: list, share: float):
    if not sorted_values:
        return None
    return sorted_values[min(len(sorted_values) - 1, int(len(sorted_values) * share))]


def _floor(t):
    return t.replace(second=0, microsecond=0)


# ---------------------------------------------------------------- a stage's settings right now
def snapshot(stage: str) -> dict:
    """What decides a stage's load right now: its bots and its settings. Stored with each test
    run, so a result can always be traced back to the settings that gave it."""
    cfg = stage_queue.settings_of(stage)
    bots = list(Bot.objects.filter(stage=stage, desired_running=True, delete_requested=False)
                .order_by("name").values("name", "state", "rate_limit"))
    parallel = cfg.get("parallel")
    limits = [b["rate_limit"] or 0 for b in bots]                   # 0 = no limit
    return {
        "bots_on": len(bots),
        "bots_running": sum(b["state"] == Bot.State.RUNNING for b in bots),
        "parallel": parallel, "batch_size": cfg.get("batch_size"), "max_attempts": cfg.get("max_attempts"),
        "mode": reader_mode() if stage == "reader" else stage_mode(stage),
        "enabled": stage_queue.is_enabled(stage) if stage in stage_queue.CAN_SWITCH_OFF else True,
        "rate_limits": limits,                                      # calls per second, one per bot (OCR)
        # the most items this stage can work on at the same moment
        "at_once": len(bots) * parallel if parallel else None,
        # all bots limited: together they can't start more calls per second than this
        "calls_per_second_cap": round(sum(limits), 2) if limits and all(limits) else None,
    }


# ---------------------------------------------------------------- measuring a period
def measure(stage: str, start, end) -> dict:
    """What the stage did between start and end. OCR is measured from its calls (exact to the
    second, with answer times); the other stages from the per-minute counts, whole minutes only
    (the minute a run starts in also holds work from before the start, so it is left out)."""
    if stage == "ocr":
        return _measure_ocr(start, end)
    first = _floor(start) + timedelta(minutes=1) if start != _floor(start) else start
    last = _floor(end)
    minutes = max((last - first).total_seconds() / 60, 0)
    rows = StageMinute.objects.filter(stage=stage, minute__gte=first, minute__lt=last)
    done = rows.aggregate(n=Sum("done"))["n"] or 0
    failed = rows.aggregate(n=Sum("failed"))["n"] or 0
    return {"minutes": round(minutes, 1), "done": done, "failed": failed,
            "failure_rate": _rate(failed, done + failed),
            "per_minute": round(done / minutes, 1) if minutes else 0.0}


def _measure_ocr(start, end) -> dict:
    minutes = max((end - start).total_seconds() / 60, 0)
    rows = list(OcrCall.objects.filter(called_at__gte=start, called_at__lt=end)
                .values_list("duration_ms", "ok", "status_code", "raw_response__message", "error"))
    ok = sum(1 for r in rows if r[1])
    failed = len(rows) - ok
    good = sorted(r[0] for r in rows if r[1] and r[0] is not None)
    busy_ms = sum(r[0] or 0 for r in rows)
    reasons = defaultdict(int)
    for ms, is_ok, status, said, error in rows:
        if not is_ok:
            reasons[f"HTTP {status}" + (f": {str(said)[:60]}" if said else "") if status is not None
                    else (error.split(":")[0] or "No answer").strip()[:60]] += 1
    top = max(reasons.items(), key=lambda kv: kv[1])[0] if reasons else ""
    return {"minutes": round(minutes, 1), "done": ok, "failed": failed, "failure_rate": _rate(failed, len(rows)),
            "per_minute": round(ok / minutes, 1) if minutes else 0.0,
            "calls": len(rows), "p50_ms": _percentile(good, 0.5), "p95_ms": _percentile(good, 0.95),
            # average number of calls running at the same moment: total call time / length of the run
            "at_once": round(busy_ms / (minutes * 60_000), 1) if minutes else 0.0,
            "top_error": top}


# ---------------------------------------------------------------- every stage, now
def overview(minutes: int = 60) -> dict:
    now = timezone.now()
    since = now - timedelta(minutes=minutes)
    lines = stage_queue.line_stats()["stages"]
    totals = {r["stage"]: r for r in StageMinute.objects.filter(minute__gte=_floor(since))
              .values("stage").annotate(done=Sum("done"), failed=Sum("failed"))}
    active = defaultdict(int)
    for stage, done, failed in StageMinute.objects.filter(minute__gte=_floor(since)).values_list("stage", "done", "failed"):
        active[stage] += bool(done or failed)

    stages = []
    for name in BOT_STAGES:
        snap = snapshot(name)
        line = lines[name]
        done, failed = (totals.get(name) or {}).get("done") or 0, (totals.get(name) or {}).get("failed") or 0
        worked = active[name]                                   # minutes in the period with any work
        calls = None
        if name == "ocr":
            # OCR's failures are counted per CALL to the API (an image is tried several times, so
            # counting images would hide most of them). This is the number the OCR report shows.
            calls = OcrCall.objects.filter(called_at__gte=since)
            calls = {"ok": calls.filter(ok=True).count(), "failed": calls.filter(ok=False).count()}
        speed_now = line["per_minute"]                          # last 5 minutes
        speed_period = round(done / worked, 1) if worked else 0.0   # while it was working
        speed = speed_now or speed_period
        stages.append({
            "stage": name, "label": STAGE_LABELS[name], "unit": UNITS[name], **snap,
            "waiting": line["waiting"], "working": line["working"], "failed_for_good": _failed_for_good(name),
            "done": done, "failed": failed,
            "failure_rate": _rate(calls["failed"], calls["ok"] + calls["failed"]) if calls else _rate(failed, done + failed),
            "failures_counted_in": "calls" if calls else UNITS[name],
            "attempts": calls["ok"] + calls["failed"] if calls else done + failed,
            "minutes_worked": worked, "per_minute_now": speed_now, "per_minute_period": speed_period,
            "minutes_to_empty": round(line["waiting"] / speed, 1) if line["waiting"] and speed else None,
        })
    _give_verdicts(stages)
    all_runs = runs()
    return {"now": now, "minutes": minutes, "stages": stages, "series": _series(since, now, minutes),
            "advice": _advice(stages), "best": best_settings(stages, all_runs),
            "runs": all_runs, "run_minutes": list(RUN_MINUTES)}


def _failed_for_good(stage: str) -> int:
    if stage not in STAGES:
        return 0
    Model = IntakeImage if STAGES[stage].level == "image" else IntakeFolder
    return Model.objects.filter(stage="failed", failed_in=stage).count()


def _give_verdicts(stages: list[dict]) -> None:
    """One word per stage: off / idle / stopped / failing / bottleneck / behind / ok.
    The bottleneck is the stage whose line needs the longest time to empty."""
    behind = [s for s in stages if s["enabled"] and s["waiting"] and s["bots_running"]
              and (s["minutes_to_empty"] is None or s["minutes_to_empty"] > BEHIND_AFTER_MINUTES)]
    worst = max(behind, key=lambda s: s["minutes_to_empty"] if s["minutes_to_empty"] is not None else float("inf"),
                default=None)
    for s in stages:
        if not s["enabled"]:
            s["verdict"] = "off"
        elif s["waiting"] and not s["bots_running"]:
            s["verdict"] = "stopped"
        elif not s["waiting"] and not s["working"]:
            s["verdict"] = "idle"
        elif s["failure_rate"] >= MANY_FAILURES and s["attempts"] >= ENOUGH_ITEMS:
            s["verdict"] = "failing"
        elif s is worst:
            s["verdict"] = "bottleneck"
        elif s in behind:
            s["verdict"] = "behind"
        else:
            s["verdict"] = "ok"


def _series(since, now, minutes: int) -> dict:
    """Finished and failed items per time slot, one list per stage (for the small charts)."""
    size = next((m for m in BUCKET_MINUTES if minutes / m <= 40), 60)
    start = _floor(since)
    start -= timedelta(minutes=start.minute % size)
    slots = int((now - start).total_seconds() // (size * 60)) + 1
    out = {name: [{"t": start + timedelta(minutes=i * size), "done": 0, "failed": 0} for i in range(slots)]
           for name in BOT_STAGES}
    for stage, minute, done, failed in StageMinute.objects.filter(minute__gte=start).values_list(
            "stage", "minute", "done", "failed"):
        i = int((minute - start).total_seconds() // (size * 60))
        if stage in out and 0 <= i < slots:
            out[stage][i]["done"] += done
            out[stage][i]["failed"] += failed
    return {"bucket_minutes": size, "stages": out}


def _duration(minutes: float) -> str:
    return f"{minutes:.0f} minutes" if minutes < 90 else f"{minutes / 60:.1f} hours"


def _advice(stages: list[dict]) -> list[dict]:
    """The page's notes, most important first: level good / warn / bad."""
    notes = []
    for s in stages:
        label, unit = s["label"], s["unit"]
        if s["verdict"] == "stopped":
            text = "Switch its bots on (Pipeline page, +) or start the supervisor (make start)."
            if s["failure_rate"] >= MANY_FAILURES and s["attempts"] >= ENOUGH_ITEMS:
                text += (f" When it last worked, {round(s['failure_rate'] * 100)}% of its {s['failures_counted_in']} failed: "
                         "start it with a lower load than before.")
            notes.append({"level": "bad", "stage": s["stage"], "title": f"{label}: {s['waiting']:,} {unit} wait, but no bot is running",
                          "text": text})
        elif s["verdict"] == "failing":
            text = (f"{round(s['failure_rate'] * 100)}% of its work failed in this period. Failed work is tried again, "
                    "so more bots would add more failures, not more results. ")
            text += ("Lower the load first: fewer OCR bots, fewer items at the same time, or a limit per bot. "
                     "The OCR report shows which load the API handles best." if s["stage"] == "ocr"
                     else "Look at its errors on the Pipeline page before adding bots.")
            notes.append({"level": "bad", "stage": s["stage"], "title": f"{label} fails a lot", "text": text})
        elif s["verdict"] == "bottleneck":
            wait = (f"about {_duration(s['minutes_to_empty'])} of work at {s['per_minute_now'] or s['per_minute_period']} a minute"
                    if s["minutes_to_empty"] is not None else "and it finished nothing in this period")
            notes.append({"level": "warn", "stage": s["stage"], "title": f"{label} is the bottleneck",
                          "text": f"{s['waiting']:,} {unit} wait in its line: {wait}. This is the stage to tune. "
                                  "Add ONE bot (or raise \"items at the same time\"), run a test run, and compare."})
    idle = [s for s in stages if s["verdict"] == "idle" and s["bots_on"] > 1 and s["stage"] != "reader"]
    if idle and any(n["level"] != "good" for n in notes):
        names = ", ".join(f"{s['label']} ({s['bots_on']} bots)" for s in idle)
        notes.append({"level": "good", "stage": "", "title": "These stages have nothing to do",
                      "text": f"{names}. They keep up easily; they need no more bots."})
    if not notes:
        notes.append({"level": "good", "stage": "", "title": "No stage is behind",
                      "text": "Every line is short or empty. There is nothing to tune right now."})
    return notes


# ---------------------------------------------------------------- test runs
def _end_of(run: TuningRun, now):
    """When the run ended, or None while it is still running."""
    if run.stopped_at:
        return run.stopped_at
    return run.ends_at if run.ends_at and run.ends_at <= now else None


def start_run(stage: str, name: str = "", minutes: int | None = None, user: str = "") -> TuningRun:
    """Starts a test run of this stage with the settings it has now. A run of the same stage
    that is still going is ended first: two runs at once would measure the same work."""
    if stage not in BOT_STAGES:
        raise ValueError(f"Unknown stage '{stage}'.")
    if minutes is not None and not 1 <= minutes <= 24 * 60:
        raise ValueError("Use 1 to 1440 minutes, or no minutes to run until you stop it.")
    now = timezone.now()
    for run in TuningRun.objects.filter(stage=stage):
        if _end_of(run, now) is None:
            TuningRun.objects.filter(pk=run.pk).update(stopped_at=now)
    snap = snapshot(stage)
    if not name.strip():
        name = f"{snap['bots_on']} bot{'' if snap['bots_on'] == 1 else 's'}" + (
            f" × {snap['parallel']} at the same time" if snap["parallel"] else "")
    return TuningRun.objects.create(stage=stage, name=name.strip()[:80], started_at=now, started_by=user,
                                    ends_at=now + timedelta(minutes=minutes) if minutes else None, settings=snap)


def stop_run(run_id: int) -> bool:
    now = timezone.now()
    run = TuningRun.objects.filter(pk=run_id).first()
    if run is None or _end_of(run, now) is not None:
        return False
    TuningRun.objects.filter(pk=run_id).update(stopped_at=now)
    return True


def runs(limit: int = 60) -> list[dict]:
    now = timezone.now()
    out = []
    for run in TuningRun.objects.all()[:limit]:
        end = _end_of(run, now)
        result = measure(run.stage, run.started_at, end or now)
        out.append({
            "id": run.id, "stage": run.stage, "label": STAGE_LABELS[run.stage], "unit": UNITS[run.stage],
            "name": run.name, "started_at": run.started_at, "ended_at": end, "ends_at": run.ends_at,
            "running": end is None, "started_by": run.started_by, "settings": run.settings, "result": result,
            # too short or too little work: shown, but not used to pick the best
            "enough": end is not None and result["minutes"] >= ENOUGH_MINUTES
                      and result["done"] + result["failed"] >= ENOUGH_ITEMS,
            "best": False,
        })
    for stage in {r["stage"] for r in out}:
        judged = [r for r in out if r["stage"] == stage and r["enough"]]
        if len(judged) >= 2:
            max(judged, key=lambda r: r["result"]["per_minute"])["best"] = True
    return out


# ---------------------------------------------------------------- the best setting of each stage
# The rule, the same for every stage:
#   1. Every finished test run is one point: (bots, items at the same time) -> finished a minute, failures.
#      Runs with the same setting are added together.
#   2. A point where 20% or more failed is "too much": never the best, however fast it looks.
#   3. BEST = the SMALLEST setting that is within 10% of the highest speed. (A bigger setting
#      that is only a little faster costs more and gains nothing.)
#   4. LIMIT = the next bigger setting that was tested. It was not worth it (rule 3) or it failed
#      (rule 2), so the stage cannot handle more than BEST.
#   5. No bigger setting tested yet -> the limit is not known: test one bot more.
#      Everything failed -> test a smaller setting.
WORTH_IT = 0.10                  # a bigger setting must be this much faster to be worth it
HISTORY_DAYS = 7                 # OCR without test runs: its calls of this many days give a start
HISTORY_CALLS = 50_000


def _setting(bots, parallel, cap=None) -> str:
    text = f"{bots} bot{'' if bots == 1 else 's'}"
    if parallel:
        text += f" × {parallel} at the same time"
    return text + (f", limit {cap:g} calls a second" if cap else "")


def _points(stage_runs: list[dict]) -> list[dict]:
    """One point per tested setting, smallest setting first."""
    groups = {}
    for run in stage_runs:
        s, r = run["settings"], run["result"]
        bots = s.get("bots_running") or s.get("bots_on") or 0
        if not run["enough"] or not bots:
            continue
        key = (bots, s.get("parallel"), s.get("calls_per_second_cap"))
        g = groups.setdefault(key, {"runs": 0, "minutes": 0.0, "done": 0, "failed": 0})
        g["runs"] += 1
        g["minutes"] += r["minutes"]
        g["done"] += r["done"]
        g["failed"] += r["failed"]
    points = []
    for (bots, parallel, cap), g in groups.items():
        points.append({"bots": bots, "parallel": parallel, "cap": cap, "at_once": bots * (parallel or 1),
                       "runs": g["runs"], "minutes": round(g["minutes"], 1),
                       "per_minute": round(g["done"] / g["minutes"], 1) if g["minutes"] else 0.0,
                       "failure_rate": _rate(g["failed"], g["done"] + g["failed"]),
                       "name": _setting(bots, parallel, cap)})
    # bigger = more at the same time; with the same number, a limit makes it smaller
    return sorted(points, key=_size)


def _size(p: dict):
    return (p["at_once"], p["cap"] if p["cap"] else float("inf"), p["bots"])


def _hard_limits(stage: str, snap: dict) -> tuple[int, list[str]]:
    """Limits that no test can pass: (most bots that make sense, the reasons in words)."""
    import os

    from pipeline.config import load_config
    cfg = load_config()
    most = int(cfg.get("bots", {}).get("max_bots_per_stage", 50))
    notes = []
    if snap["mode"] == "kafka":
        partitions = int(cfg.get("kafka", {}).get("partitions", 6))
        most = min(most, partitions)
        notes.append(f"Kafka mode: the topic has {partitions} partitions, so more than {partitions} bots get no work.")
    if stage == "preprocess":
        cores = os.cpu_count() or 1
        notes.append(f"This machine has {cores} CPU cores: more than {cores} images at the same time gives no more speed.")
    return most, notes


def _ocr_history() -> dict | None:
    """OCR without test runs: which load the API handled best in its calls of the last days."""
    from . import ocr_report
    since = timezone.now() - timedelta(days=HISTORY_DAYS)
    rows = OcrCall.objects.filter(called_at__gte=since).order_by("-called_at").values_list(
        "called_at", "duration_ms", "ok")[:HISTORY_CALLS]
    levels = [lv for lv in ocr_report._by_load([{"end": at, "ms": ms, "ok": ok} for at, ms, ok in rows]) if lv["enough"]]
    if not levels:
        return None
    best = max(levels, key=lambda lv: lv["good_per_minute"])
    bots = 2 if best["top"] >= 4 else 1
    return {"bots": bots, "parallel": max(1, best["top"] // bots), "label": best["label"],
            "per_minute": best["good_per_minute"], "failure_rate": best["failure_rate"]}


def _smaller(p: dict) -> dict | None:
    if p["bots"] > 1:
        return {"bots": p["bots"] - 1, "parallel": p["parallel"]}
    if p["parallel"] and p["parallel"] > 1:
        return {"bots": 1, "parallel": p["parallel"] // 2}
    return None


def _between(best: dict, limit: dict, tested: set) -> dict | None:
    """A setting between the best and the limit that was not tested yet (the real limit is in there)."""
    tries = []
    if best["parallel"]:
        tries.append((((best["at_once"] + limit["at_once"]) // 2) // best["parallel"], best["parallel"]))
        if limit["parallel"]:
            tries.append((best["bots"], (best["parallel"] + limit["parallel"]) // 2))
    else:
        tries.append(((best["bots"] + limit["bots"]) // 2, None))
    for bots, parallel in tries:
        at_once = bots * (parallel or 1)
        if bots and best["at_once"] < at_once < limit["at_once"] and (bots, parallel) not in tested:
            return {"bots": bots, "parallel": parallel}
    return None


def best_setting(stage_row: dict, stage_runs: list[dict]) -> dict:
    """The best setting of one stage from its test runs, the limit if it was found, and what to test next.
    status: untested / too_much / searching / capped / found."""
    stage, label, unit = stage_row["stage"], stage_row["label"], stage_row["unit"]
    most_bots, limits = _hard_limits(stage, stage_row)
    points = _points(stage_runs)
    tested = {(p["bots"], p["parallel"]) for p in points}
    out = {"stage": stage, "label": label, "unit": unit, "tested": len(points), "points": points,
           "best": None, "limit": None, "next": None, "limits": limits, "from_history": False,
           "current_is_best": False, "minutes_to_empty": None}

    def finish(status, title, text, nxt=None):
        if nxt:
            nxt = {**nxt, "bots": min(nxt["bots"], most_bots)}
            nxt["name"] = _setting(nxt["bots"], nxt["parallel"])
        return {**out, "status": status, "title": title, "text": text, "next": nxt}

    if not points:
        history = _ocr_history() if stage == "ocr" else None
        if history:
            out["from_history"] = True
            return finish("untested", "No test run yet",
                          f"From its calls of the last {HISTORY_DAYS} days: the API did best with {history['label']} calls at the "
                          f"same time ({history['per_minute']} good {unit} a minute, {round(history['failure_rate'] * 100)}% failed). "
                          "Start the test runs there.", {"bots": history["bots"], "parallel": history["parallel"]})
        return finish("untested", "No test run yet",
                      "Nothing is known about this stage. Start with one bot, then add one bot for each next run.",
                      {"bots": 1, "parallel": stage_row["parallel"]})

    healthy = [p for p in points if p["failure_rate"] < MANY_FAILURES]
    if not healthy:
        smallest = points[0]
        nxt = _smaller(smallest)
        return finish("too_much", "Every tested setting is too much",
                      f"Even the smallest one ({smallest['name']}) had {round(smallest['failure_rate'] * 100)}% failures. "
                      + ("Test a smaller setting." if nxt else
                         "It cannot go smaller. Set a limit per bot (Bots page), or the service behind this stage has a problem."),
                      nxt)

    top = max(p["per_minute"] for p in healthy)
    best = min((p for p in healthy if p["per_minute"] >= top * (1 - WORTH_IT)), key=_size)
    out["best"] = best
    out["current_is_best"] = (stage_row["bots_on"], stage_row["parallel"]) == (best["bots"], best["parallel"])
    if stage_row["waiting"] and best["per_minute"]:
        out["minutes_to_empty"] = round(stage_row["waiting"] / best["per_minute"], 1)
    speed = f"{best['per_minute']} {unit} a minute"

    bigger = [p for p in points if _size(p) > _size(best)]
    if bigger:
        limit = dict(bigger[0])
        if limit["failure_rate"] >= MANY_FAILURES:
            limit["reason"] = f"{round(limit['failure_rate'] * 100)}% failed"
        elif limit["per_minute"] <= best["per_minute"]:
            limit["reason"] = f"not faster ({limit['per_minute']} a minute)"
        else:
            gain = round((limit["per_minute"] / best["per_minute"] - 1) * 100) if best["per_minute"] else 0
            limit["reason"] = f"only {gain}% faster ({limit['per_minute']} a minute)"
        out["limit"] = limit
        nxt = _between(best, limit, tested)
        return finish("found", f"Best: {best['name']}",
                      f"It gives {speed}. More does not help: {limit['name']} was {limit['reason']}."
                      + (" To find the limit more exactly, test one setting between the two." if nxt else ""), nxt)

    if best["bots"] >= most_bots:
        return finish("capped", f"Best: {best['name']}",
                      f"It gives {speed}, and it is the most bots this stage can use. " + " ".join(limits))
    return finish("searching", f"Best so far: {best['name']}",
                  f"It gives {speed}. Nothing bigger was tested, so the limit is not known yet. Test one bot more.",
                  {"bots": best["bots"] + 1, "parallel": best["parallel"]})


def best_settings(stages: list[dict], all_runs: list[dict]) -> list[dict]:
    return [best_setting(s, [r for r in all_runs if r["stage"] == s["stage"] and not r["running"]]) for s in stages]
