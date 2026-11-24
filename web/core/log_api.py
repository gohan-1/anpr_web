"""
The Logs page: reads the log FILES the web app and the bots write (settings.py "Logging").

    GET /api/logs/            which files exist (one per process: web.log, ocr-1.log ...)
    GET /api/logs/lines/      the newest lines of one file, or of all of them mixed by time, filtered
                              by level, by function and by words (e.g. "decide folder=car_001")
    GET/POST /api/logs/functions/   the functions that can be traced in depth, and the switch
                              (pipeline/tracing.py: every call logs its inputs, result and time)

Only the END of a file is read (the newest MAX_BYTES), so a big file never slows the page.
Nothing here writes or deletes: the files are cut and cleaned by the logging setup itself.
"""
import logging
import re
from datetime import datetime, timezone as dt_timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from . import schema as docs

logger = logging.getLogger(__name__)

FILE_NAME = re.compile(r"^[A-Za-z0-9._-]+\.log(\.\d+)?$")       # ocr-1.log, ocr-1.log.3 (never a path)
# 2026-11-23 15:27:53,730 INFO    bots.runner run:176: settings bot=trip-1 ...
LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),(\d{3}) ([A-Z]+)\s+(\S+) (\S+):(\d+): (.*)$")
# lines written before the function name was added:  ... INFO    bots.runner: settings ...
OLD_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),(\d{3}) ([A-Z]+)\s+(\S+): (.*)$")
# Modules whose functions can be traced: imported so the list is complete even in the web app
TRACED_MODULES = ("core.ocr_results", "core.stage_queue", "bots.handlers", "pipeline.api_client",
                  "pipeline.processor", "services.reader.scanner", "services.reader.kafka_intake")
LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
MAX_BYTES = 2 * 1024 * 1024          # read at most this much from the end of one file
MAX_BYTES_EACH = 512 * 1024          # ...and this much per file when all files are mixed
DEFAULT_LIMIT, MAX_LIMIT = 300, 2000


def log_dir() -> Path:
    return Path(settings.LOG_DIR)


def log_files() -> list[Path]:
    """Every log file, the ones being written first (name.log), then their older parts (name.log.1)."""
    folder = log_dir()
    if not folder.is_dir():
        return []
    files = [p for p in folder.iterdir() if p.is_file() and FILE_NAME.match(p.name)]
    return sorted(files, key=lambda p: (not p.name.endswith(".log"), p.name))


def read_entries(path: Path, max_bytes: int) -> tuple[list[dict], bool]:
    """The newest lines of one file as entries (oldest first). Lines that don't start with a
    time (a traceback's lines) belong to the entry above them. Returns (entries, cut): cut is
    True when the file was longer than max_bytes, so older lines were left out."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            f.seek(max(0, size - max_bytes))
            text = f.read().decode("utf-8", errors="replace")
    except OSError:
        return [], False
    cut = size > max_bytes
    lines = text.splitlines()
    if cut and lines:
        lines = lines[1:]                           # the first line is probably half a line
    zone = ZoneInfo(settings.TIME_ZONE)             # log times are written in the server's time zone
    entries: list[dict] = []
    for line in lines:
        m = LINE.match(line)
        old = None if m else OLD_LINE.match(line)
        if m or old:
            time_, ms, level, logger = (m or old).group(1, 2, 3, 4)
            function, line_no, message = (m[5], int(m[6]), m[7]) if m else ("", None, old[5])
            when = datetime.strptime(time_, "%Y-%m-%d %H:%M:%S").replace(microsecond=int(ms) * 1000, tzinfo=zone)
            entries.append({"time": when.astimezone(dt_timezone.utc).isoformat().replace("+00:00", "Z"),
                            "level": level, "logger": logger, "function": function, "line": line_no,
                            # the full name the Logs page filters on: core.ocr_results._decide
                            "where": f"{logger}.{function}" if function else logger,
                            "trace": message.startswith("TRACE "), "message": message, "file": path.name})
        elif entries:
            entries[-1]["message"] += "\n" + line
    return entries, cut


@docs.LOG_FILES
@api_view(["GET"])
def log_file_list(request):
    """The log files, and whether logs are being saved at all."""
    files = []
    for p in log_files():
        st = p.stat()
        files.append({"name": p.name, "size_bytes": st.st_size, "current": p.name.endswith(".log"),
                      "modified_at": datetime.fromtimestamp(st.st_mtime, dt_timezone.utc)})
    return Response({"saving": bool(settings.LOG_FILE), "level": settings.LOG_LEVEL,
                     "folder": str(log_dir()), "files": files})


@docs.LOG_LINES
@api_view(["GET"])
def log_lines(request):
    """Newest lines first. ?file=ocr-1.log (default: all current files mixed by time)
    &level=WARNING (that level and worse) &function=core.ocr_results._decide (that function only)
    &q=decide folder=car_001 (every word must be in the line) &trace=1 (only in-depth lines) &limit=300"""
    name = request.query_params.get("file", "") or "all"
    level = (request.query_params.get("level", "") or "DEBUG").upper()
    words = request.query_params.get("q", "").lower().split()
    function = request.query_params.get("function", "").strip()
    only_trace = request.query_params.get("trace", "") in ("1", "true")
    if level not in LEVELS:
        return Response({"detail": "level must be DEBUG, INFO, WARNING or ERROR."}, status=status.HTTP_400_BAD_REQUEST)
    try:
        limit = min(max(int(request.query_params.get("limit", DEFAULT_LIMIT)), 1), MAX_LIMIT)
    except ValueError:
        return Response({"detail": "limit must be a number."}, status=status.HTTP_400_BAD_REQUEST)

    available = {p.name: p for p in log_files()}
    if name == "all":
        paths, each = [p for p in available.values() if p.name.endswith(".log")], MAX_BYTES_EACH
    elif name in available:                         # only names from our own listing: never a path
        paths, each = [available[name]], MAX_BYTES
    else:
        return Response({"detail": f"No log file named '{name}'."}, status=status.HTTP_404_NOT_FOUND)

    entries, cut = [], False
    for p in paths:
        found, was_cut = read_entries(p, each)
        entries += found
        cut = cut or was_cut
    if len(paths) > 1:
        entries.sort(key=lambda e: e["time"])       # ISO times in UTC sort correctly as text
    least = LEVELS[level]
    counts: dict[str, int] = {}                     # every function that wrote a line: the page's "Function" list
    for e in entries:
        counts[e["where"]] = counts.get(e["where"], 0) + 1
    matched = [e for e in entries
               if LEVELS.get(e["level"], 20) >= least
               and (not function or e["where"] == function)
               and (not only_trace or e["trace"])
               and all(w in f'{e["where"]} {e["message"]}'.lower() for w in words)]
    newest = matched[-limit:][::-1]
    return Response({"file": name, "entries": newest, "matched": len(matched), "scanned": len(entries),
                     "older_lines_not_read": cut,
                     "functions": [{"name": n, "lines": c} for n, c in sorted(counts.items())]})


def _traceable() -> list[dict]:
    """Every function marked @traced, and whether its tracing is on."""
    import importlib

    from pipeline import tracing

    from .models import TracedFunction
    for module in TRACED_MODULES:
        importlib.import_module(module)             # fills tracing.REGISTRY
    on = set(TracedFunction.objects.values_list("name", flat=True))
    env_names, env_all = tracing.always_on()
    return [{"name": name, **info, "traced": name in on or env_all or name in env_names,
             "always_on": env_all or name in env_names}               # set in the env file: not switchable here
            for name, info in sorted(tracing.REGISTRY.items())]


@docs.LOG_FUNCTIONS
@api_view(["GET", "POST"])
def log_functions(request):
    """GET: the traceable functions. POST {"name": "core.ocr_results._decide", "traced": true}
    switches one on or off; {"name": "*", "traced": false} switches all off."""
    from pipeline import tracing

    from .models import TracedFunction
    if request.method == "POST":
        name, on = request.data.get("name"), request.data.get("traced")
        known = {f["name"] for f in _traceable()}
        if not isinstance(on, bool):
            return Response({"detail": "traced must be true or false."}, status=status.HTTP_400_BAD_REQUEST)
        if name == "*" and not on:
            TracedFunction.objects.all().delete()
        elif name not in known:
            return Response({"detail": f"'{name}' is not a traceable function."}, status=status.HTTP_400_BAD_REQUEST)
        elif on:
            TracedFunction.objects.get_or_create(name=name, defaults={"enabled_by": request.user.get_username()})
        else:
            TracedFunction.objects.filter(name=name).delete()
        tracing.refresh(force=True)                 # this process at once; the bots within a few seconds
        logger.info("tracing %s for function=%s by=%s", "ON" if on else "OFF", name, request.user.get_username())
    return Response({"functions": _traceable(), "applies_within_seconds": tracing.REFRESH_SECONDS})
