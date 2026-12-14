"""
The driving direction of a folder's car, from the folder's .json file (the camera system writes it).

    {"correction": {..., "direction": "reverse", "is_exit": 0, ...}}

    direction   how the car drove past the camera: "reverse", "forward", ... or null (not known)
    is_exit     1 = the camera is at an exit gate, 0 = at an entry gate

read_site()        where and when the pictures were taken (location, gate, camera): see below.
read_direction()   only READS the two values. A folder whose file has no direction gets "" for it
                   and is never checked for its direction.
check_direction()  the rule (the words are in config/settings.yaml, block direction_check):

    gate                  right direction
    exit  (is_exit 1)     reverse, moving away, rear
    entry (is_exit 0)     forward, approaching, front

    Any other word at that gate is the WRONG direction.
"""
from __future__ import annotations

import os

from .config import load_config

# Used when settings.yaml has no direction_check block. The words in use are in that file.
DEFAULT_WORDS = {"exit_words": ["reverse", "moving away", "rear"],
                 "entry_words": ["forward", "approaching", "front"]}

NO_DIRECTION = {"", "n/a", "na", "none", "null", "unknown", "-"}     # written instead of leaving it empty


def read_direction(camera_json) -> tuple[str, bool | None]:
    """(direction, is_exit) from the content of a folder's .json file.
    direction is "" when the file has none (the folder is then not checked); the gate is still given,
    so a ticket can show "entry" or "exit". is_exit is None when the file does not say 0 or 1: a
    direction without a known gate cannot be checked, so it is dropped too. No file: ("", None)."""
    if not isinstance(camera_json, dict):
        return "", None
    inner = camera_json.get("correction")
    data = inner if isinstance(inner, dict) else camera_json          # the values sit inside "correction"
    is_exit = {"0": False, "1": True, "false": False, "true": True}.get(str(data.get("is_exit")).strip().lower())
    direction = data.get("direction")
    direction = " ".join(direction.split()).lower() if isinstance(direction, str) else ""
    if direction in NO_DIRECTION or is_exit is None:
        return "", is_exit
    return direction[:32], is_exit


def _clean(word) -> str:
    return " ".join(str(word).split()).lower()


def direction_settings(cfg: dict | None = None) -> dict:
    """{"enabled", "exit_words", "entry_words"} from settings.yaml; ANPR_DIRECTION_CHECK (1/0) wins for enabled."""
    block = (cfg if cfg is not None else load_config()).get("direction_check") or {}
    enabled = bool(block.get("enabled", True))
    env = os.environ.get("ANPR_DIRECTION_CHECK", "").strip().lower()
    if env:
        enabled = env in ("1", "true", "yes", "on")
    return {"enabled": enabled,
            **{key: [_clean(w) for w in (block.get(key) or DEFAULT_WORDS[key])] for key in DEFAULT_WORDS}}


def check_direction(direction: str, is_exit: bool | None, cfg: dict | None = None) -> tuple[bool | None, str]:
    """(verdict, expected) for one folder.
    verdict   True = right direction, False = WRONG direction, None = not checked
              (no direction, gate not known, or the check is switched off)
    expected  the words that are right at this gate, e.g. "forward, approaching, front" ("" when not checked)"""
    settings = direction_settings(cfg)
    direction = _clean(direction or "")
    if not settings["enabled"] or not direction or is_exit is None:
        return None, ""
    right = settings["exit_words" if is_exit else "entry_words"]
    return direction in right, ", ".join(right)


# ---------------------------------------------------------------- where the picture was taken
# Field of the folder (IntakeFolder) -> where it is in the .json file. Shown on every ticket.
SITE_FIELDS = {"location": 120, "location_id": 32, "entrance": 120, "access_point_id": 32,
               "camera_ip": 64, "event_time": 32}


def read_site(camera_json) -> dict:
    """Where and when the camera took the pictures, from the content of a folder's .json file:

        location          "Mazaya Center"        the site                     (correction.location)
        location_id       "173"                  its number                   (correction.location_id)
        entrance          "5655-Gate3 Entry1"    the gate / area of the site  (correction.entrance_Name)
        access_point_id   "5655"                 that gate's number           (correction.access_point_id)
        camera_ip         "192.168.179.11"       the camera                   (correction.anpr.camer_ip)
        event_time        "2026-11-11 08:01:29"  as the camera wrote it       (correction.event_datetime)

    Every value is text; a value the file does not have is "". No file = all "". """
    empty = {name: "" for name in SITE_FIELDS}
    if not isinstance(camera_json, dict):
        return empty
    inner = camera_json.get("correction")
    data = inner if isinstance(inner, dict) else camera_json
    anpr = data.get("anpr") if isinstance(data.get("anpr"), dict) else {}
    found = {"location": data.get("location"), "location_id": data.get("location_id"),
             "entrance": data.get("entrance_Name"), "access_point_id": data.get("access_point_id"),
             "camera_ip": anpr.get("camer_ip") or anpr.get("camera_ip"), "event_time": data.get("event_datetime")}
    return {name: (" ".join(str(found[name]).split())[:size] if found[name] not in (None, "") else "")
            for name, size in SITE_FIELDS.items()}
