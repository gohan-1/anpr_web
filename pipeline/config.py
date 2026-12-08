"""Loads config/settings.yaml once and exposes it as a dict."""
import os
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get("ANPR_CONFIG", ROOT / "config" / "settings.yaml"))


@lru_cache
def load_config() -> dict:
    with open(CONFIG_PATH) as f:
        cfg = yaml.safe_load(f)
    if os.environ.get("ANPR_API_KEY"):
        cfg["api"]["api_key"] = os.environ["ANPR_API_KEY"]
    if os.environ.get("ANPR_USE_PREFECT"):          # "0"/"1": tests switch Prefect off this way
        cfg["pipeline"]["use_prefect"] = os.environ["ANPR_USE_PREFECT"].strip().lower() in ("1", "true", "yes")
    return cfg


# The confidence limits: the ONE place in the code where these numbers are written.
# The values in use are in config/settings.yaml under "stages:" (or saved on the Pipeline page);
# these are only used when the file has no value. Never write 0.95 / 0.79 / 0.40 / 0.85 anywhere
# else: read them with stage_defaults("ocr") or, in Django, stage_queue.settings_of("ocr").
DEFAULT_STAGE_SETTINGS = {
    "ocr": {                                        # compared with the best PLATE confidence of a folder
        "trip_if_confidence_at_least": 0.95,        # at or above -> create the trip
        "llm_if_confidence_at_least": 0.79,         # at or above (but below the trip limit) -> LLM
        "manual_if_confidence_at_least": 0.40,      # at or above (but below the LLM limit) -> manual review;
    },                                              # below, or no plate -> discard
    "llm": {                                        # compared with the confidence in the LLM's answer
        "trip_if_confidence_at_least": 0.85,        # at or above -> create the trip, below -> manual review
    },
}


def stage_defaults(stage: str) -> dict:
    """A stage's settings from settings.yaml, with the limits above for anything the file leaves out."""
    return {**DEFAULT_STAGE_SETTINGS.get(stage, {}), **load_config().get("stages", {}).get(stage, {})}


def reader_mode() -> str:
    """How reader bots find new folders: "scan" (folders on disk) or "kafka" (the folders topic).
    ANPR_READER_MODE in the env file wins over reader.mode in settings.yaml."""
    return (os.environ.get("ANPR_READER_MODE") or load_config()["reader"].get("mode", "scan")).strip().lower()


def stage_mode(stage: str) -> str:
    """How a stage's bots get their work: "postgres" (the PostgreSQL line) or "kafka" (its topic).
    ANPR_<STAGE>_MODE in the env file (e.g. ANPR_OCR_MODE) wins over stages.<stage>.mode in settings.yaml."""
    value = os.environ.get(f"ANPR_{stage.upper()}_MODE") or load_config()["stages"].get(stage, {}).get("mode", "postgres")
    return value.strip().lower()