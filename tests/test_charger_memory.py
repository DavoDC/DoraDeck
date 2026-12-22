"""A live camera with rooms but no dock position keeps its floor's saved dock, so the baked dock disc is erased and redrawn."""
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_doradeck_edit as t  # noqa: E402
import doradeck_edit as ed  # noqa: E402
import edit_core as ec  # noqa: E402

KEY = t.SAVED_KEY
SLUG_JSON = "floor-zone-m.json"
DOCK = {"x": 1200, "y": -300, "a": 0}


def floor_memory(cache_dir, cam, png=t.PNG):
    """Runs EditHandler._floor_memory against a stand-in server that only has the attributes it reads."""
    fake = SimpleNamespace(cache_dir=cache_dir, fixture=False,
                           _maps_list=lambda: [{"key": KEY, "name": "Zone M", "active": False}])
    return ed.EditHandler._floor_memory(fake, KEY, cam, png, None)


def with_dock(cam):
    got = copy.deepcopy(cam)
    got["charger_position"] = copy.deepcopy(DOCK)
    return got


def without_dock(cam):
    gone = copy.deepcopy(cam)
    gone.pop("charger_position", None)
    return gone


def test_missing_dock_is_filled_from_the_floors_saved_copy(tmp_path):
    cache = tmp_path / "cache"
    floor_memory(cache, with_dock(t.CAMERA))  # saves the floor with its dock
    live = without_dock(t.CAMERA)
    before = copy.deepcopy(live)
    got, _, _ = floor_memory(cache, live)
    assert got["charger_position"] == DOCK, "saved dock position was not restored"
    assert ec.map_layout(got)["charger"], "map_layout draws no dock icon, so the baked disc is not erased"
    assert [r["name"] for r in ec.map_layout(got)["rooms"]] == ["Zone A"]
    assert live == before, "the live camera dict was mutated"
    saved = json.loads((cache / SLUG_JSON).read_bytes())["attrs"]
    assert saved["charger_position"] == DOCK, "the copy saved over the good dock lost its charger"


def test_live_dock_wins_and_is_saved(tmp_path):
    cache = tmp_path / "cache"
    floor_memory(cache, with_dock(t.CAMERA))
    moved = with_dock(t.CAMERA)
    moved["charger_position"] = {"x": 1500, "y": -100, "a": 90}  # the robot reports its dock: its own value is the truth
    got, _, _ = floor_memory(cache, moved)
    assert got["charger_position"] == moved["charger_position"]
    saved = json.loads((cache / SLUG_JSON).read_bytes())["attrs"]
    assert saved["charger_position"] == moved["charger_position"]


def test_no_saved_copy_and_no_dock_is_unchanged(tmp_path):
    cache = tmp_path / "cache"
    live = without_dock(t.CAMERA)
    got, png, stale = floor_memory(cache, live)
    assert got == live, "with no saved dock the live camera must pass through as today"
    assert png == t.PNG and stale is None
