"""History floor tagging from the saved-floor camera stamps (floor_stamps)."""
import json
from datetime import datetime

import floor_stamps as fs


def cam(n, name, at):
    return {"entity_id": f"camera.dora_l40_map_{n}", "attributes": {"map_name": name, "updated_at": at}}


def ts(s):
    return datetime.fromisoformat(s).timestamp()


STATES = [cam(1, "LowerMap", "2026-12-15T14:25:33.4"), cam(2, "UpperMap", "2026-12-15T16:23:42.4"),
          {"entity_id": "camera.dora_l40_map", "attributes": {"map_name": "Live", "updated_at": "2026-12-15T20:22:27"}},
          {"entity_id": "camera.other_map_1", "attributes": {"map_name": "X", "updated_at": "2026-12-15T10:00:00"}}]


def test_stamps_come_only_from_this_devices_numbered_saved_cameras():
    s = fs.camera_stamps(STATES, "vacuum.dora_l40")
    assert set(s) == {"LowerMap", "UpperMap"}
    assert s["UpperMap"] == ts("2026-12-15T16:23:42.4")


def test_bad_stamps_are_skipped_never_a_crash():
    bad = [cam(1, "A", "nope"), cam(2, "", "2026-12-15T10:00:00"), {"entity_id": "camera.dora_l40_map_3"}, "x", None]
    assert fs.camera_stamps(bad, "vacuum.dora_l40") == {}
    assert fs.camera_stamps(None, "vacuum.dora_l40") == {}


def test_record_keeps_each_new_stamp_once_and_survives_a_bad_file(tmp_path):
    fs.record(tmp_path, {"UpperMap": 1000.0})
    fs.record(tmp_path, {"UpperMap": 1000.0})  # unchanged: not added twice
    fs.record(tmp_path, {"UpperMap": 5000.0})
    assert fs.load(tmp_path) == {"UpperMap": [1000.0, 5000.0]}
    (tmp_path / fs.FILE).write_text("not json", encoding="utf-8")
    assert fs.load(tmp_path) == {}


def test_a_run_gets_the_floor_whose_stamp_is_nearest_its_start_or_end():
    store = {"UpperMap": [ts("2026-12-15T16:23:42")], "LowerMap": [ts("2026-12-15T14:25:33")]}
    whole = {"timestamp": ts("2026-12-15T16:24:18"), "end": ts("2026-12-15T18:26:00")}
    rooms = {"timestamp": ts("2026-12-15T14:00:00"), "end": ts("2026-12-15T14:25:00")}
    old = {"timestamp": ts("2026-12-08T16:24:00"), "end": None}
    fs.tag_runs([whole, rooms, old], store)
    assert [r["floor"] for r in (whole, rooms, old)] == ["Upper", "Lower", None]


def test_tag_survives_odd_runs(tmp_path):
    runs = [{}, {"timestamp": True, "end": "x"}]
    assert [r["floor"] for r in fs.tag_runs(runs, {"A": [1.0]})] == [None, None]
    assert fs.short_name("UpperMap") == "Upper" and fs.short_name("Map") == "Map"
    json.dumps(runs)


def test_a_guessed_room_list_that_fits_one_floor_names_it_and_is_marked_a_guess():
    floors = {"UpperMap": {"1": "Room 1", "2": "Zone P"}, "LowerMap": {"1": "Zone N E", "2": "Zone N B", "3": "Zone P"}}
    rooms = lambda *n: {"global": False, "rooms": [{"name": x} for x in n]}
    runs = [{"guess": rooms("Zone N E", "Zone N B")}, {"guess": rooms("Zone P")}, {"guess": rooms("Nowhere")},
            {"guess": {"global": True, "rooms": []}}, {"floor": "Upper", "guess": rooms("Zone N E")}, {}]
    fs.infer_from_rooms(runs, floors)
    assert [(r.get("floor"), r["floor_guess"]) for r in runs] == [("Lower", True), (None, False), (None, False), (None, False), ("Upper", False), (None, False)]
