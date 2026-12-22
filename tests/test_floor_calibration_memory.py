"""A live camera with rooms but no calibration points keeps its floor's saved calibration, never drops it."""
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_doradeck_edit as t  # noqa: E402
import doradeck_edit as ed  # noqa: E402
import edit_core as ec  # noqa: E402
import planner  # noqa: E402

KEY = t.SAVED_KEY
SLUG_JSON = "floor-zone-m.json"


def floor_memory(cache_dir, cam, png=t.PNG):
    """Runs EditHandler._floor_memory against a stand-in server that only has the attributes it reads."""
    fake = SimpleNamespace(cache_dir=cache_dir, fixture=False,
                           _maps_list=lambda: [{"key": KEY, "name": "Zone M", "active": False}])
    return ed.EditHandler._floor_memory(fake, KEY, cam, png, None)


def without_calibration(cam):
    gone = copy.deepcopy(cam)
    del gone["calibration_points"]
    return gone


def test_missing_calibration_is_filled_from_the_floors_saved_copy(tmp_path):
    cache = tmp_path / "cache"
    first_cam, _, _ = floor_memory(cache, copy.deepcopy(t.CAMERA))  # saves the floor with its calibration
    live = without_calibration(t.CAMERA)
    before = copy.deepcopy(live)
    got, _, stale = floor_memory(cache, live)
    assert got["calibration_points"] == first_cam["calibration_points"], "saved calibration was not restored"
    assert [r["name"] for r in ec.map_layout(got)["rooms"]] == ["Zone A"]
    planner._calibration(got)  # planner.analyse can read it: no 'no calibration points' error
    assert live == before, "the live camera dict was mutated"
    assert stale, "the saved copy is served dated, as the offline floor fallback does"
    saved = json.loads((cache / SLUG_JSON).read_bytes())["attrs"]
    assert saved["calibration_points"] == first_cam["calibration_points"], "the copy saved over the good one lost calibration"


def test_live_calibration_wins_and_is_saved(tmp_path):
    cache = tmp_path / "cache"
    floor_memory(cache, copy.deepcopy(t.CAMERA))
    moved = copy.deepcopy(t.CAMERA)
    for p in moved["calibration_points"]:
        p["map"]["x"] += 10  # the robot re-calibrated: its own points are the truth
    got, _, _ = floor_memory(cache, moved)
    assert got["calibration_points"] == moved["calibration_points"]
    saved = json.loads((cache / SLUG_JSON).read_bytes())["attrs"]
    assert saved["calibration_points"] == moved["calibration_points"]


def test_no_saved_copy_and_no_calibration_is_unchanged(tmp_path):
    cache = tmp_path / "cache"
    live = without_calibration(t.CAMERA)
    got, png, stale = floor_memory(cache, live)
    assert got == live, "with no saved calibration the live camera must pass through as today"
    assert png == t.PNG and stale is None
