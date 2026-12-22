"""Offline floor switching: a floor seen once with rooms keeps its rooms, per floor, when the robot is offline."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_doradeck_edit as t  # noqa: E402

OFFLINE = {"friendly_name": "Saved Map Zone M"}  # what the integration serves offline: no rooms, no calibration


def rooms_of(s, key):
    status, _, body = t.fetch_bytes(s, "/api/map" + ("" if key == "current" else "?map=" + key))
    assert status == 200
    return json.loads(body)


def test_saved_floor_keeps_its_rooms_when_the_robot_goes_offline(tmp_path):
    state = {"cam": t.CAMERA}
    s = t.start_maps(tmp_path, lambda: t.MAPS, lambda k: (state["cam"], t.PNG), cache_dir=tmp_path / "cache")
    online = rooms_of(s, t.SAVED_KEY)
    assert [r["name"] for r in online["rooms"]] == ["Zone A"]
    state["cam"] = OFFLINE
    off = rooms_of(s, t.SAVED_KEY)
    assert [r["name"] for r in off["rooms"]] == ["Zone A"], "offline saved floor drew no rooms (flat blob)"
    assert off.get("stale_at")


def test_one_floors_cache_never_paints_the_other_floor(tmp_path):
    other = json.loads(json.dumps(t.CAMERA))
    other["rooms"] = {"9": dict(t.CAMERA["rooms"]["2"], room_id=9, name="Zone M room")}
    s = t.start_maps(tmp_path, lambda: t.MAPS, lambda k: (other, t.PNG), map_source=lambda: (t.CAMERA, t.PNG),
                     cache_dir=tmp_path / "cache")
    assert [r["name"] for r in rooms_of(s, "current")["rooms"]] == ["Zone A"]
    assert [r["name"] for r in rooms_of(s, t.SAVED_KEY)["rooms"]] == ["Zone M room"]
