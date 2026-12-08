"""
Two addresses for monitoring. No login needed: they are called by programs, not people.

    GET /health/     "is the web app alive and can it reach the database?"   200 = yes, 503 = no
                     (for the load balancer, Docker, Kubernetes)
    GET /metrics/    the pipeline's numbers in Prometheus text format. Prometheus reads it every 15 s.

Everything is read from the database: nothing is counted in memory, so it is the same answer
from every web worker, and it survives a restart.
"""
from datetime import timedelta

from django.db import connection
from django.db.models import Avg, Count
from django.http import HttpResponse, JsonResponse
from django.utils import timezone

from core import stage_queue
from core.models import Bot, IntakeFolder, IntakeImage, LlmCall, ManualEntry, OcrCall, Trip
from pipeline.config import load_config
from pipeline.stages import BOT_STAGES


def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception as exc:                      # database down: say so, with 503
        return JsonResponse({"status": "error", "database": f"{type(exc).__name__}: {exc}"[:300]}, status=503)
    return JsonResponse({"status": "ok", "database": "ok"})


class Lines:
    """Collects metric lines:  name{label="value"} number"""

    def __init__(self):
        self.out, self.seen = [], set()

    def add(self, name: str, help_text: str, value, kind: str = "gauge", **labels) -> None:
        if name not in self.seen:                 # HELP and TYPE once per metric name
            self.seen.add(name)
            self.out += [f"# HELP {name} {help_text}", f"# TYPE {name} {kind}"]
        text = ",".join(f'{k}="{v}"' for k, v in labels.items())
        self.out.append(f"{name}{{{text}}} {float(value or 0)}" if text else f"{name} {float(value or 0)}")

    def text(self) -> str:
        return "\n".join(self.out) + "\n"


def metrics(request):
    m = Lines()
    now = timezone.now()
    stats = stage_queue.line_stats()              # the same numbers the Pipeline page shows

    # ---- the lines: how much waits, how much is being worked on, the speed
    for stage, s in stats["stages"].items():
        m.add("anpr_stage_waiting", "Items waiting in the line of a stage", s["waiting"], stage=stage)
        m.add("anpr_stage_working", "Items a bot of the stage holds right now", s["working"], stage=stage)
        m.add("anpr_stage_done_per_minute", "Items the stage finished per minute (last 5 min)", s["per_minute"], stage=stage)

    # ---- every status, as the tables have it (done, manual, discard, failed, read, ...)
    for status, n in stats["folders"].items():
        m.add("anpr_folders", "Folders per status", n, status=status)
    for status, n in stats["images"].items():
        m.add("anpr_images", "Images per status", n, status=status)

    # ---- failed items, per stage they failed in
    failed = dict(IntakeImage.objects.filter(stage="failed").values_list("failed_in").annotate(n=Count("id")))
    for stage, n in dict(IntakeFolder.objects.filter(stage="failed").values_list("failed_in").annotate(n=Count("id"))).items():
        failed[stage] = failed.get(stage, 0) + n
    for stage in BOT_STAGES:
        m.add("anpr_failed_items", "Items marked failed, per stage they failed in", failed.get(stage, 0), stage=stage)

    # ---- bots: alive = sent a heartbeat within bots.stale_after_seconds
    alive_since = now - timedelta(seconds=load_config()["bots"]["stale_after_seconds"])
    alive = dict(Bot.objects.filter(last_heartbeat__gte=alive_since).values_list("stage").annotate(n=Count("id")))
    total = dict(Bot.objects.values_list("stage").annotate(n=Count("id")))
    for stage in BOT_STAGES:
        m.add("anpr_bots_alive", "Bots of a stage with a fresh heartbeat", alive.get(stage, 0), stage=stage)
        m.add("anpr_bots_dead", "Bots of a stage without a fresh heartbeat", total.get(stage, 0) - alive.get(stage, 0), stage=stage)

    # ---- the OCR API, last 5 minutes
    recent = OcrCall.objects.filter(called_at__gte=now - timedelta(minutes=5))
    calls = dict(recent.values_list("ok").annotate(n=Count("id")))
    m.add("anpr_ocr_calls_5m", "OCR API calls in the last 5 minutes", calls.get(True, 0), result="ok")
    m.add("anpr_ocr_calls_5m", "OCR API calls in the last 5 minutes", calls.get(False, 0), result="failed")
    avg_ms = recent.filter(ok=True).aggregate(a=Avg("duration_ms"))["a"]
    m.add("anpr_ocr_call_seconds", "Average time of an answered OCR API call (last 5 min)", (avg_ms or 0) / 1000)

    # ---- work waiting on something outside the bots
    m.add("anpr_manual_open", "Folders waiting for a person in manual review", ManualEntry.objects.filter(action="").count())
    m.add("anpr_manual_unsent", "Manual entries not yet sent to Kafka", ManualEntry.objects.filter(sent_at=None).count())
    m.add("anpr_trips_unsent", "Trips not yet sent to Kafka", Trip.objects.filter(sent_at=None).count())
    m.add("anpr_llm_unanswered", "LLM requests without an answer yet", LlmCall.objects.filter(answered_at=None).count())

    return HttpResponse(m.text(), content_type="text/plain; version=0.0.4; charset=utf-8")