"""
Reader tests (the scanning code reader bots use in scan mode: services/reader/scanner.py). They use a throwaway SQLite database and temporary folders,
so your real data and database are never touched.  Run: pytest -q tests/test_reader.py
"""
import importlib
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp())
LOW, HIGH = TMP / "low", TMP / "high"

# --- point the app at a test database and test sources BEFORE importing it ---
os.environ["ANPR_DB_PATH"] = str(TMP / "test.sqlite3")
cfg = yaml.safe_load(open(ROOT / "config" / "settings.yaml"))
cfg["reader"]["sources"] = [
    {"name": "low-accuracy", "path": str(LOW), "accuracy": "low", "priority": 1},
    {"name": "high-accuracy", "path": str(HIGH), "accuracy": "high", "priority": 2},
]
cfg["reader"]["min_folder_age_seconds"] = 0
yaml.safe_dump(cfg, open(TMP / "settings.yaml", "w"))
os.environ["ANPR_CONFIG"] = str(TMP / "settings.yaml")
if "pipeline.config" in sys.modules:                 # make sure the test config is the one loaded
    importlib.reload(sys.modules["pipeline.config"])

import services.common.django_setup  # noqa: E402,F401
from django.core.management import call_command  # noqa: E402

from core.models import IntakeFolder, IntakeImage  # noqa: E402
from core.models import StageSettings  # noqa: E402
from core import stage_queue  # noqa: E402
from services.reader.scanner import Shard, Source, scan_source  # noqa: E402

EXT = {".jpg", ".png"}
LOW_SRC = Source("low-accuracy", LOW, "low", 1)


@pytest.fixture(scope="module", autouse=True)
def database():
    call_command("migrate", verbosity=0)


@pytest.fixture(autouse=True)
def clean():
    IntakeFolder.objects.all().delete()
    StageSettings.objects.all().delete()
    for root in (LOW, HIGH):
        if root.exists():
            for p in sorted(root.rglob("*"), reverse=True):
                p.unlink() if p.is_file() else p.rmdir()
        root.mkdir(parents=True, exist_ok=True)


def make_folder(root: Path, name: str, contents=(b"image-a", b"image-b")) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    for i, data in enumerate(contents):
        (folder / f"cam_{i}.jpg").write_bytes(data)
    (folder / "notes.txt").write_text("not an image")
    return folder


def scan(src=LOW_SRC, shard="1/1", min_age=0):
    return scan_source(src, Shard.parse(shard), "test", extensions=EXT, min_age_seconds=min_age, workers=4)


# ---------------------------------------------------------------- sharding
def test_shards_split_every_folder_exactly_once():
    names = [f"car_{i:04}" for i in range(600)]
    shards = [Shard.parse(f"{n}/3") for n in (1, 2, 3)]
    owners = Counter(sum(s.owns(name) for s in shards) for name in names)
    assert owners == {1: 600}                      # every folder has exactly one owner
    per_shard = [sum(s.owns(n) for n in names) for s in shards]
    assert all(150 < c < 250 for c in per_shard)   # and the split is roughly even


@pytest.mark.parametrize("bad", ["0/2", "3/2", "two", "1-2"])
def test_bad_shard_values_are_rejected(bad):
    with pytest.raises(ValueError):
        Shard.parse(bad)


# ---------------------------------------------------------------- scanning
def test_scan_reads_images_and_flags_duplicates():
    make_folder(LOW, "car_1", contents=(b"same", b"same", b"other"))
    r = scan()
    assert (r.seen, r.registered, r.images, r.errors) == (1, 1, 3, [])
    folder = IntakeFolder.objects.get()
    assert (folder.accuracy, folder.priority, folder.image_count, folder.duplicate_count) == ("low", 1, 3, 1)
    assert [i.is_duplicate for i in folder.images.all()] == [False, True, False]
    assert len(folder.images.first().sha256) == 64


def test_scanning_twice_registers_nothing_new():
    make_folder(LOW, "car_1")
    assert scan().registered == 1
    again = scan()
    assert (again.registered, again.already_known) == (0, 1)


def test_folders_still_being_written_wait_for_a_later_scan():
    make_folder(LOW, "car_1")
    r = scan(min_age=3600)
    assert (r.too_new, r.registered) == (1, 0)


def test_two_reader_copies_share_the_work_without_overlap():
    for i in range(40):
        make_folder(LOW, f"car_{i}", contents=(f"{i}".encode(),))
    a, b = scan(shard="1/2"), scan(shard="2/2")
    assert a.registered + b.registered == 40
    assert a.registered > 0 and b.registered > 0
    assert IntakeFolder.objects.values("path").distinct().count() == 40


def test_missing_source_is_reported_not_crashed():
    r = scan(Source("gone", TMP / "missing", "low", 1))
    assert r.registered == 0 and "not found" in r.errors[0]


# ---------------------------------------------------------------- the first line
def test_low_accuracy_folders_come_first_in_the_line():
    make_folder(HIGH, "car_high")              # registered first...
    scan(Source("high-accuracy", HIGH, "high", 2))
    make_folder(LOW, "car_low")                # ...low accuracy arrives later
    scan()
    line = stage_queue.take("preprocess", "test-bot", 10)
    assert [i.folder.name for i in line] == ["car_low", "car_low", "car_high", "car_high"]


def test_with_preprocessing_switched_off_images_go_straight_to_ocr():
    make_folder(LOW, "car_1")
    stage_queue.set_enabled("preprocess", False)
    scan()
    assert set(IntakeImage.objects.values_list("stage", flat=True)) == {"cleaned"}


def test_registered_images_enter_the_first_line():
    make_folder(LOW, "car_1", contents=(b"same", b"same", b"other"))
    make_folder(HIGH, "car_2")
    (LOW / "empty_car").mkdir()
    scan()
    scan(Source("high-accuracy", HIGH, "high", 2))
    stages = {(i.folder.name, i.file_name): (i.stage, i.priority) for i in IntakeImage.objects.all()}
    assert stages[("car_1", "cam_0.jpg")] == ("new", 1)
    assert stages[("car_1", "cam_1.jpg")] == ("skipped", 1)      # duplicate: never processed
    assert stages[("car_2", "cam_0.jpg")] == ("new", 2)          # high accuracy: after low
    folders = dict(IntakeFolder.objects.values_list("name", "stage"))
    assert folders == {"car_1": "reading", "car_2": "reading", "empty_car": "manual"}


def test_the_folders_json_file_is_not_an_image():
    folder = make_folder(LOW, "car_1")
    (folder / "car_1_1001.json").write_text('{"correction": {"anpr": {"category": "R", "text": "87728"}}}')
    broken = make_folder(LOW, "car_2")
    (broken / "car_2.json").write_text("{not json")
    make_folder(LOW, "car_3")                                      # no json file at all
    scan_source(LOW_SRC, Shard.parse("1/1"), "test", extensions=EXT | {".json"}, min_age_seconds=0, workers=4)
    rows = {f.name: f for f in IntakeFolder.objects.all()}
    assert set(rows) == {"car_1", "car_2", "car_3"}                # a broken or missing .json never blocks a folder
    assert not IntakeImage.objects.filter(file_name__endswith=".json").exists()     # never sent to OCR
    assert rows["car_1"].image_count == 2


# ---------------------------------------------------------------- direction (from the folder's .json file)
@pytest.mark.parametrize("content, expected", [
    ({"correction": {"direction": "reverse", "is_exit": 0}}, ("reverse", False)),
    ({"correction": {"direction": " Moving  Away ", "is_exit": 1}}, ("moving away", True)),
    ({"direction": "forward", "is_exit": "1"}, ("forward", True)),            # not inside "correction"
    ({"correction": {"direction": None, "is_exit": 1}}, ("", True)),          # no direction: not checked,
    ({"correction": {"direction": "N/A", "is_exit": 0}}, ("", False)),        # the gate is still known
    ({"correction": {"direction": "", "is_exit": 0}}, ("", False)),
    ({"correction": {"direction": "reverse"}}, ("", None)),                   # gate unknown: cannot be checked
    ({"correction": {"is_exit": 1}}, ("", True)),
    (None, ("", None)),                                                       # no file, or not valid JSON
    (["a list"], ("", None)),
])
def test_read_direction(content, expected):
    from pipeline.direction import read_direction
    assert read_direction(content) == expected


def test_scan_saves_the_direction_of_the_json_file():
    import json
    with_direction, without = make_folder(LOW, "car_1"), make_folder(LOW, "car_2")
    (with_direction / "car_1.json").write_text(json.dumps({"correction": {"direction": "reverse", "is_exit": 1}}))
    (without / "car_2.json").write_text(json.dumps({"correction": {"direction": None, "is_exit": 1}}))
    make_folder(LOW, "car_3")                                                 # no .json file at all
    scan()
    saved = {f.name: (f.direction, f.is_exit) for f in IntakeFolder.objects.all()}
    assert saved == {"car_1": ("reverse", True), "car_2": ("", True), "car_3": ("", None)}


@pytest.mark.parametrize("direction, is_exit, verdict", [
    ("reverse", True, True), ("moving away", True, True), ("rear", True, True),          # exit gate: right
    ("forward", False, True), ("approaching", False, True), ("front", False, True),      # entry gate: right
    ("forward", True, False), ("approaching", True, False), ("front", True, False),      # exit gate: wrong
    ("reverse", False, False), ("moving away", False, False), ("rear", False, False),    # entry gate: wrong
    ("sideways", True, False), ("sideways", False, False),                               # any other word: wrong
    (" Moving  AWAY ", True, True),                                                      # letters and spaces
    ("", True, None), ("", None, None), ("reverse", None, None),                         # not checked
])
def test_check_direction(direction, is_exit, verdict):
    from pipeline.direction import check_direction
    assert check_direction(direction, is_exit)[0] is verdict


def test_check_direction_names_what_was_expected_and_follows_the_settings(monkeypatch):
    from pipeline.direction import check_direction
    assert check_direction("reverse", False) == (False, "forward, approaching, front")
    assert check_direction("forward", True) == (False, "reverse, moving away, rear")
    own = {"direction_check": {"enabled": True, "exit_words": ["Out"], "entry_words": ["in"]}}
    assert check_direction("out", True, own) == (True, "out")                 # the words come from the settings
    assert check_direction("reverse", True, own) == (False, "out")
    assert check_direction("reverse", False, {"direction_check": {"enabled": False}}) == (None, "")   # switched off
    monkeypatch.setenv("ANPR_DIRECTION_CHECK", "0")                           # the env file wins
    assert check_direction("reverse", False) == (None, "")


# ---------------------------------------------------------------- location, gate, camera (from the .json file)
SITE_FILE = {"correction": {"anpr": {"camer_ip": "192.168.179.11"}, "location": "Mazaya  Center", "location_id": 173,
                            "entrance_Name": "5655-Gate3 Entry1", "access_point_id": "5655",
                            "event_datetime": "2026-11-11 08:01:29", "direction": None, "is_exit": 0}}
SITE = {"location": "Mazaya Center", "location_id": "173", "entrance": "5655-Gate3 Entry1", "access_point_id": "5655",
        "camera_ip": "192.168.179.11", "event_time": "2026-11-11 08:01:29"}
NO_SITE = {name: "" for name in SITE}


def test_read_site():
    from pipeline.direction import read_site
    assert read_site(SITE_FILE) == SITE
    assert read_site({"correction": {"location": "Al Bandar", "anpr": None}}) == {**NO_SITE, "location": "Al Bandar"}
    assert read_site(None) == NO_SITE and read_site(["a list"]) == NO_SITE and read_site({}) == NO_SITE


def test_scan_saves_where_the_pictures_were_taken():
    import json
    (make_folder(LOW, "car_1") / "car_1.json").write_text(json.dumps(SITE_FILE))
    make_folder(LOW, "car_2")                                                 # no .json file
    scan()
    saved = {f.name: {name: getattr(f, name) for name in SITE} for f in IntakeFolder.objects.all()}
    assert saved == {"car_1": SITE, "car_2": NO_SITE}
    assert IntakeFolder.objects.get(name="car_1").is_exit is False            # the gate, also without a direction


def test_fill_site_details_fills_old_folders_from_disk():
    import json
    (make_folder(LOW, "car_1") / "car_1.json").write_text(json.dumps(SITE_FILE))
    make_folder(LOW, "car_2")
    scan()
    IntakeFolder.objects.update(**NO_SITE)                                    # as if registered before the fields existed
    call_command("fill_site_details", verbosity=0)
    assert {name: getattr(IntakeFolder.objects.get(name="car_1"), name) for name in SITE} == SITE
    assert IntakeFolder.objects.get(name="car_2").location == ""


# ---------------------------------------------------------------- the site camera's own plate read (.json "anpr")
CAMERA_FILE = {"correction": {"location": "Mazaya Center",
                              "anpr": {"category": "R", "text": " 87728 ", "country": "Ras Al Khaimah",
                                       "confidence": "100", "message": "R_CCL_", "camer_ip": "192.168.179.11"}}}
CAMERA = {"camera_plate_code": "R", "camera_plate_number": "87728", "camera_plate_city": "RAK",
          "camera_confidence": "100", "camera_message": "R_CCL_"}
NO_CAMERA = {name: "" for name in CAMERA}


def test_read_camera_plate():
    from pipeline.direction import read_camera_plate
    assert read_camera_plate(CAMERA_FILE) == CAMERA                           # the city as one fixed name
    no_plate = {"correction": {"anpr": {"category": "", "text": "", "country": "", "confidence": "", "message": "NP_"}}}
    assert read_camera_plate(no_plate) == {**NO_CAMERA, "camera_message": "NP_"}
    assert read_camera_plate({"correction": {"anpr": None}}) == NO_CAMERA
    assert read_camera_plate(None) == NO_CAMERA and read_camera_plate(["a list"]) == NO_CAMERA
    assert read_camera_plate({}) == NO_CAMERA


def test_scan_saves_the_camera_plate_read_and_fill_does_old_folders():
    import json
    (make_folder(LOW, "car_1") / "car_1.json").write_text(json.dumps(CAMERA_FILE))
    make_folder(LOW, "car_2")                                                 # no .json file
    scan()
    saved = {f.name: {name: getattr(f, name) for name in CAMERA} for f in IntakeFolder.objects.all()}
    assert saved == {"car_1": CAMERA, "car_2": NO_CAMERA}
    IntakeFolder.objects.update(**NO_CAMERA)                                  # as if registered before the fields existed
    call_command("fill_site_details", "--camera", verbosity=0)
    assert {name: getattr(IntakeFolder.objects.get(name="car_1"), name) for name in CAMERA} == CAMERA
    assert IntakeFolder.objects.get(name="car_2").camera_message == ""


def test_read_transaction():
    from pipeline.direction import read_transaction
    data = {"correction": {"transactionid": "10011794377906581", "trigger_type": 0,
                           "is_anpr_foucs_backward": 1, "is_lpr_focus_backward": 0}}
    assert read_transaction(data) == {"transaction_id": "10011794377906581", "trigger_type": "0",
                                      "anpr_focus_backward": "1", "lpr_focus_backward": "0"}
    empty = {"transaction_id": "", "trigger_type": "", "anpr_focus_backward": "", "lpr_focus_backward": ""}
    assert read_transaction(None) == empty and read_transaction({}) == empty
