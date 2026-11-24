"""
In-depth logging of ONE function, switched on and off while everything runs.

    from pipeline.tracing import traced

    @traced
    def decide(images, cfg): ...

A @traced function behaves exactly as before. When its tracing is switched ON (Logs page ->
"Detailed tracing", or ANPR_TRACE in the env file) every call writes to the log:

    call  images=[IntakeImage(id=12, file_name='a.jpg', stage='read', confidence=0.93), ...] cfg={...}
    return ('needs_trip', 'R87728 read with ...', IntakeImage(id=12, ...)) seconds=0.0004
    (or)  raised ValueError: ... seconds=0.0004      with the traceback

The lines carry the function's own name, so the Logs page can show that function alone.

HOW it is switched: the names of the traced functions are rows of the TracedFunction table.
Every process (web app, each bot) re-reads them at most every REFRESH_SECONDS, so a switch on
the Logs page reaches every bot within a few seconds, without restarting anything.
    ANPR_TRACE=core.ocr_results._decide,pipeline.api_client.parse_response   always on, as well
    ANPR_TRACE=*                                                             every traced function

Passwords, tokens and keys are never written: values whose name looks secret are shown as ***.
Long values are cut. When tracing is OFF the cost is one set lookup per call.
"""
from __future__ import annotations

import functools
import inspect
import logging
import os
import threading
import time

REFRESH_SECONDS = 5
MAX_VALUE = 400             # characters of one value
MAX_LINE = 6000             # characters of one whole line
MAX_ITEMS = 30              # items shown of a list / dict
SECRET_WORDS = ("password", "passwd", "secret", "token", "api_key", "apikey", "credential", "authorization", "auth")
# Columns never printed for a database row: big, or secret
SKIP_FIELDS = {"api_response", "raw_response", "api_password_encrypted", "candidates", "quality_details",
               "sha256", "size_bytes", "total_bytes", "modified_at", "folder_modified_at"}   # ...or just noise

REGISTRY: dict[str, dict] = {}          # "core.ocr_results._decide" -> {"module", "function", "doc"}

_enabled: frozenset[str] = frozenset()
_database_names: frozenset[str] = frozenset()
_all = False
_checked_at = 0.0
_lock = threading.Lock()


def _from_env() -> tuple[frozenset[str], bool]:
    names = {n.strip() for n in os.environ.get("ANPR_TRACE", "").split(",") if n.strip()}
    return frozenset(names - {"*"}), "*" in names


def _from_database(even_in_transaction: bool = False) -> frozenset[str]:
    """The functions switched on from the Logs page. Empty when there is no database (a plain
    script), or when it can't be asked right now: tracing must never break the real work."""
    try:
        from django.apps import apps
        if not apps.ready:
            return frozenset()
        from django.db import connection
        if connection.in_atomic_block and not even_in_transaction:
            return _database_names                  # never add a query inside someone's transaction
        opened_here = connection.connection is None
        try:
            return frozenset(apps.get_model("core", "TracedFunction").objects.values_list("name", flat=True))
        finally:
            if opened_here and not connection.in_atomic_block:
                connection.close()                  # a worker thread must not keep a connection for this
    except Exception:
        return frozenset()


def refresh(force: bool = False) -> None:
    """Re-reads which functions are traced. force=True: now (the Logs page, right after a switch)."""
    global _enabled, _all, _checked_at, _database_names
    now = time.monotonic()
    if not force and now - _checked_at < REFRESH_SECONDS:
        return
    with _lock:
        if not force and now - _checked_at < REFRESH_SECONDS:
            return
        _checked_at = now
        env_names, _all = _from_env()
        _database_names = _from_database(even_in_transaction=force)
        _enabled = env_names | _database_names


def is_traced(name: str) -> bool:
    refresh()
    return _all or name in _enabled


def always_on() -> tuple[frozenset[str], bool]:
    """(names, everything) switched on by ANPR_TRACE: the Logs page can't switch those off."""
    return _from_env()


# ---------------------------------------------------------------- values as text
def _is_secret(name: str) -> bool:
    name = name.lower()
    return any(word in name for word in SECRET_WORDS)


def describe(value, depth: int = 0) -> str:
    """One value as short, readable text. Never raises."""
    try:
        if value is None or isinstance(value, (bool, int, float)):
            return repr(value)
        if isinstance(value, str):
            return repr(value if len(value) <= MAX_VALUE else value[:MAX_VALUE] + f"...[{len(value)} characters]")
        if isinstance(value, bytes):
            return f"<{len(value)} bytes>"
        if hasattr(value, "isoformat"):                                      # dates and times
            return value.isoformat(timespec="seconds") if hasattr(value, "hour") else value.isoformat()
        if depth >= 3:
            return f"<{type(value).__name__}>"
        if isinstance(value, dict):
            items = [f"{k!r}: {'***' if _is_secret(str(k)) else describe(v, depth + 1)}"
                     for k, v in list(value.items())[:MAX_ITEMS]]
            more = f", ...{len(value) - MAX_ITEMS} more" if len(value) > MAX_ITEMS else ""
            return "{" + ", ".join(items) + more + "}"
        if isinstance(value, (list, tuple, set, frozenset)):
            items = [describe(v, depth + 1) for v in list(value)[:MAX_ITEMS]]
            more = [f"...{len(value) - MAX_ITEMS} more"] if len(value) > MAX_ITEMS else []
            open_, close = ("[", "]") if isinstance(value, list) else ("(", ")") if isinstance(value, tuple) else ("{", "}")
            return open_ + ", ".join(items + more) + close
        meta = getattr(value, "_meta", None)
        if meta is not None and hasattr(meta, "concrete_fields"):            # a database row
            parts = []
            for f in meta.concrete_fields:
                if f.name in SKIP_FIELDS or _is_secret(f.name):
                    continue
                v = value.__dict__.get(f.attname)
                if v in (None, "", 0, False) and not f.primary_key:
                    continue                                                 # empty columns say nothing
                parts.append(f"{f.attname}={describe(v, depth + 1)}")
            return f"{type(value).__name__}({', '.join(parts)})"
        if hasattr(value, "__dataclass_fields__"):
            parts = [f"{name}={'***' if _is_secret(name) else describe(getattr(value, name, None), depth + 1)}"
                     for name in value.__dataclass_fields__ if name not in ("raw", "calls")]
            return f"{type(value).__name__}({', '.join(parts)})"
        text = repr(value)
        return text if len(text) <= MAX_VALUE else text[:MAX_VALUE] + "..."
    except Exception as exc:                                                 # a broken __repr__
        return f"<{type(value).__name__}: not shown ({type(exc).__name__})>"


def _arguments(signature: inspect.Signature | None, args, kwargs) -> str:
    try:
        bound = signature.bind_partial(*args, **kwargs).arguments if signature else {}
    except TypeError:
        bound = {}
    if not bound and (args or kwargs):
        bound = {**{f"arg{i}": a for i, a in enumerate(args)}, **kwargs}
    return " ".join(f"{name}={'***' if _is_secret(name) else describe(value)}" for name, value in bound.items())


# ---------------------------------------------------------------- the decorator
def traced(func):
    """Marks a function as traceable (see the top of this file)."""
    name = f"{func.__module__}.{func.__qualname__}"
    logger = logging.getLogger(func.__module__)
    code = func.__code__
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        signature = None
    REGISTRY[name] = {"module": func.__module__, "function": func.__qualname__,
                      "doc": (inspect.getdoc(func) or "").strip().split("\n\n")[0].replace("\n", " ")[:300]}

    def write(level: int, message: str, exc_info=None) -> None:
        # the line is filed under the traced function itself (its name and first line), not under this file
        if len(message) > MAX_LINE:
            message = message[:MAX_LINE] + f"...[cut: {len(message)} characters]"
        logger.handle(logger.makeRecord(logger.name, level, code.co_filename, code.co_firstlineno, message, (),
                                        exc_info, func=func.__qualname__))

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        if not (_all or name in _enabled) and time.monotonic() - _checked_at < REFRESH_SECONDS:
            return func(*args, **kwargs)                    # the usual case: off, nothing to do
        if not is_traced(name) or not logger.isEnabledFor(logging.INFO):
            return func(*args, **kwargs)
        write(logging.INFO, f"TRACE call {_arguments(signature, args, kwargs)}".rstrip())
        started = time.perf_counter()
        try:
            result = func(*args, **kwargs)
        except Exception as exc:
            write(logging.ERROR, f"TRACE raised {type(exc).__name__}: {exc} seconds={time.perf_counter() - started:.4f}",
                  exc_info=(type(exc), exc, exc.__traceback__))
            raise
        write(logging.INFO, f"TRACE return {describe(result)} seconds={time.perf_counter() - started:.4f}")
        return result

    wrapper.traced_name = name
    return wrapper
