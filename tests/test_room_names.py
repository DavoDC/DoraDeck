"""Room names resolve per floor and per task: a task's rooms are named from the floor the task belongs to,
whichever floor is active or viewed, online or offline. 'Room N' only when a name was never seen."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_doradeck_edit as t  # noqa: E402

FIRST = {"2": "Kitchen", "3": "TV Room", "4": "Wash house", "6": "Hallway", "10": "Dining Table", "11": "Entrance"}
SECOND = {"1": "Room 1", "2": "Room 2", "3": "Room 3", "4": "Room 4"}


def _opt(room, suction=1, cycles=1):
    return str((0x43 << 24) | (suction << 16) | (0x10 << 8) | (cycles << 8) | room)


def _task(tid, map_id, rooms):
    return {"id": tid, "enabled": True, "invalid": False, "time": "11:00", "repeats": "1111111", "once": False,
            "map_id": str(map_id), "suction_level": 0, "water_volume": 0, "options": [_opt(r) for r in rooms]}


def _state(selected="SecondFloor", state="docked", with_rooms=True):
    rooms = {"FirstFloor": [{"id": int(k), "name": v} for k, v in FIRST.items()],
             "SecondFloor": [{"id": int(k), "name": v} for k, v in SECOND.items()]}
    attrs = {"friendly_name": "Dora", "selected_map": selected, "selected_map_id": 6 if selected == "SecondFloor" else 1,
             "schedule": [_task(31, 1, [6, 2, 11]), _task(32, 1, [3, 4, 10]), _task(40, 6, [1, 2, 4])]}
    if with_rooms:
        attrs["rooms"] = rooms
    return {"entity_id": "vacuum.dora_l40", "state": state, "attributes": attrs}


def _cam(name, map_id, names):
    return {"saved_at": "2026-12-08T10:00:00", "attrs": {"map_id": map_id, "map_name": name,
            "rooms": {k: {"room_id": int(k), "name": v, "visibility": "Visible", "x0": 0, "y0": 0, "x1": 9, "y1": 9} for k, v in names.items()}}}


def _seed(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "floor-firstfloor.json").write_text(json.dumps(_cam("FirstFloor", 1, FIRST)), "utf-8")
    (cache / "floor-secondfloor.json").write_text(json.dumps(_cam("SecondFloor", 6, SECOND)), "utf-8")
    return cache


def _tasks(tmp_path, state):
    s = t.start_cached(tmp_path, lambda: state)
    try:
        _, _, body = t.call(s, "GET", "/api/state")
        return {x["id"]: [r["name"] for r in x["rooms"]] for x in json.loads(body)["tasks"]}
    finally:
        s.shutdown()
        s.server_close()


def test_tasks_name_rooms_from_their_own_floor_not_the_active_one(tmp_path):
    _seed(tmp_path)
    got = _tasks(tmp_path, _state("SecondFloor"))
    assert got[31] == ["Hallway", "Kitchen", "Entrance"]
    assert got[32] == ["TV Room", "Wash house", "Dining Table"]
    assert got[40] == ["Room 1", "Room 2", "Room 4"]  # the second floor's own names


def test_names_survive_a_state_with_no_rooms_offline(tmp_path):
    _seed(tmp_path)
    online = _tasks(tmp_path, _state("SecondFloor"))
    off = _tasks(tmp_path, _state(None, state="unavailable", with_rooms=False))
    assert off[31] == online[31] == ["Hallway", "Kitchen", "Entrance"]
    assert off[32] == online[32] == ["TV Room", "Wash house", "Dining Table"]


def test_unknown_floor_prefers_a_real_name_over_a_default(tmp_path):
    state = _state("SecondFloor")
    state["attributes"]["schedule"] = [_task(50, 99, [2, 3, 4])]
    got = _tasks(tmp_path, state)
    assert got[50] == ["Kitchen", "TV Room", "Wash house"]


def test_preview_names_a_deleted_task_rooms_per_floor():
    import edit_core as ec
    pv = ec.preview(_state("SecondFloor")["attributes"], [], [31], names_store={"floors": {"FirstFloor": FIRST, "SecondFloor": SECOND}, "map_ids": {"1": "FirstFloor", "6": "SecondFloor"}})
    assert pv["deletes"][0]["room_names"] == ["Hallway", "Kitchen", "Entrance"]
