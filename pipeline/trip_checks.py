"""
The extra checks a TRIP could get before it is created (plan steps 5 and 6), read from PAR's saved answer
(IntakeImage.api_response). Nothing here changes a route yet: `manage.py trip_check_report` only COUNTS
how many past trips each check would have stopped, so you can decide which ones are worth switching on.

The checks (the same ideas as the C# Image Review Bot, FIX-013):
  few_engines       PAR's "engine_matched" < MIN_ENGINES: fewer than 2 of its engines read this plate
  low_char          a character of the plate ("plate_detail"[].conf) below MIN_CHAR_CONF
  city_not_in_list  the city (after api_client.normalize_city) is not in KNOWN_CITIES
  no_code           no plate code read, and the plate is not a taxi (taxi plates have no code)
A value PAR did not send is never counted as failing; it is counted as "not in the answer" instead.
"""
from __future__ import annotations

from pipeline.api_client import _plate_confidence, normalize_city

MIN_ENGINES = 2
MIN_CHAR_CONF = 95          # 0-100, as PAR sends it; 95 itself passes (Plate_Review_Guide.pdf)
# the C# bot's list (lstCorrectCities) plus KSA: about half the trips are KSA plates (trip_check_report)
KNOWN_CITIES = {"Dubai", "Abu Dhabi", "Sharjah", "RAK", "Ajman", "Fujairah", "UAQ",
                "Oman", "Government", "Bahrain", "Kuwait", "Qatar", "KSA"}

CHECKS = {
    "few_engines": f"engine_matched below {MIN_ENGINES}",
    "low_char": f"a character below {MIN_CHAR_CONF}",
    "city_not_in_list": "city not in the list",
    "   ": "no code (not a taxi)",
}


def best_plate(answer) -> dict | None:
    """The "plate_" entry the pipeline used: the one with text and the highest plate_conf
    (the same pick as api_client.parse_response). None when the answer has no plate."""
    if not isinstance(answer, dict):
        return None
    plates = [p for p in answer.get("plate_") or [] if isinstance(p, dict) and p.get("text")]
    return max(plates, key=lambda p: _plate_confidence(p) or 0) if plates else None


def _number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def look(answer, min_engines: int = MIN_ENGINES, min_char: float = MIN_CHAR_CONF) -> dict:
    """What PAR's answer says about its plate, and which checks it would fail:
        {"engines": 3 or None, "min_char": 97.0 or None, "city": "Dubai", "code": "R", "taxi": False,
         "fails": ["few_engines", ...], "missing": ["engines", "min_char"]}"""
    plate = best_plate(answer)
    if plate is None:
        return {"engines": None, "min_char": None, "city": "", "code": "", "taxi": False,
                "fails": [], "missing": ["plate"]}
    engines = _number(answer.get("engine_matched"))
    chars = [_number(c.get("conf")) for c in plate.get("plate_detail") or [] if isinstance(c, dict)]
    chars = [c * 100 if c <= 1 else c for c in chars if c is not None]     # 0..1 -> 0..100, like _confidence
    min_conf = min(chars) if chars else None
    city = normalize_city(plate.get("cityName"))
    code = str(plate.get("category") or "").strip()
    taxi = "taxi" in str(plate.get("platetype") or "").lower()

    fails, missing = [], []
    if engines is None:
        missing.append("engines")
    elif engines < min_engines:
        fails.append("few_engines")
    if min_conf is None:
        missing.append("min_char")
    elif min_conf < min_char:
        fails.append("low_char")
    if city not in KNOWN_CITIES:
        fails.append("city_not_in_list")
    if not code and not taxi:
        fails.append("no_code")
    return {"engines": int(engines) if engines is not None else None, "min_char": min_conf, "city": city,
            "code": code, "taxi": taxi, "fails": fails, "missing": missing}

