"""Cleaning History tab data (history_view, GET /api/history) and the robot heading the map marker turns by."""
import json
from pathlib import Path

import doradeck_edit as ed
import dreame_sched as ds
import edit_core as ec
import probe
from test_live_endpoint import CAM_ATTRS, SETTINGS, get_json, start, stop
from test_live_position import cam

HISTORY = json.loads((Path(__file__).parent / "fixtures" / "ha_history_sample.json").read_text(encoding="utf-8"))


def test_view_lists_every_run_newest_first_with_numbers_and_totals():
    v = probe.history_view(HISTORY)
    assert [r["minutes"] for r in v["runs"]] == [11, 38, 24, 15, 52, 9]
    assert [r["area_m2"] for r in v["runs"]] == [4, 21, 13, 8, 29, 3]
    assert v["totals"] == {"area_m2": 78, "minutes": 149, "cycles": 6}


def test_only_a_run_the_sensor_calls_unfinished_is_red():
    v = probe.history_view(HISTORY)
    assert [r["ok"] for r in v["runs"]] == [True, True, True, False, True, True]  # the 12-06 run is "interrupted"
    assert probe.history_view({"attributes": {"x": {"timestamp": 1, "completed": False}}})["runs"][0]["ok"] is False


def test_garbage_gives_no_runs_never_a_crash():
    for bad in (None, {}, {"attributes": None}, {"attributes": {"a": "text", "b": {"timestamp": True}, "c": {"timestamp": "x"}}}):
        assert probe.history_view(bad) == {"runs": [], "totals": {"area_m2": 0, "minutes": 0, "cycles": 0}}


def test_odd_values_become_none_not_zero_runs():
    v = probe.history_view({"attributes": {"r": {"timestamp": 1796727600, "cleaning_time": "soon", "cleaned_area": None}}})
    assert v["runs"][0]["minutes"] is None and v["runs"][0]["area_m2"] is None


def test_endpoint_serves_the_view_from_the_history_sensor(tmp_path, monkeypatch):
    seen = []

    def get(path, settings):
        seen.append(path)
        assert path == "/api/states/sensor.dora_l40_cleaning_history", path  # one read, GET only, the history sensor
        return HISTORY
    srv = start(tmp_path, monkeypatch, get)
    try:
        status, out = get_json(srv, "/api/history")
    finally:
        stop(srv)
    assert status == 200 and out["ok"] is True
    assert out["totals"]["cycles"] == 6 and len(out["runs"]) == 6
    assert seen == ["/api/states/sensor.dora_l40_cleaning_history"]


def test_endpoint_says_not_found_when_the_sensor_is_absent_offline_fixture(tmp_path, monkeypatch):
    srv = start(tmp_path, monkeypatch, lambda p, s: {}, fixture=str(Path(__file__).parent / "fixtures" / "ha_state_sample.json"))
    try:
        status, out = get_json(srv, "/api/history")
    finally:
        stop(srv)
    assert status == 200 and out["ok"] is False and out["status"] == "not found" and out["runs"] == []


def test_live_payload_carries_the_robot_heading():
    assert ed.live_payload({}, CAM_ATTRS, "t")["robot_angle"] == 216
    assert ed.live_payload({}, {}, "t")["robot_angle"] is None
    assert ed.live_payload({}, {"vacuum_position": {"x": 1, "y": 2, "a": "up"}}, "t")["robot_angle"] is None


def test_saved_robot_position_keeps_its_heading_through_the_crop():
    layout = ec.map_layout(cam(vacuum_position={"x": -2000, "y": 8000, "a": 187}))
    assert layout["robot"]["a"] == 187
    assert "a" not in ec.map_layout(cam(vacuum_position={"x": -2000, "y": 8000}))["robot"]


def test_task_type_status_is_not_an_outcome():
    """The real sensor's status is the task type (Room cleaning), so only completed decides red."""
    from probe import history_view
    attrs = {"a": {"timestamp": 1796390400, "status": "Room cleaning", "completed": True},
             "b": {"timestamp": 1796390500, "status": "Cleaning", "completed": False}}
    runs = history_view({"attributes": attrs})["runs"]
    assert [r["ok"] for r in runs] == [False, True]


def test_run_kind_and_blocked_rooms_come_from_status_and_blocked_rooms():
    from probe import history_view
    attrs = {"a": {"timestamp": 1796390400, "status": "Cleaning", "completed": True},
             "b": {"timestamp": 1796390500, "status": "Room cleaning", "completed": True,
                   "blocked_rooms": {"4": "Blocked by door"}}}
    b, a = history_view({"attributes": attrs})["runs"]
    assert a["kind"] == "Whole home" and b["kind"] == "Selected rooms"
    assert b["blocked"] == ["Room 4: Blocked by door"] and a["blocked"] == []
