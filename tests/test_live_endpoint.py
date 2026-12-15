"""GET /api/live: one cached Home Assistant read (vacuum state plus map camera), read-only, offline-safe.

Real camera attribute names come from the Tasshack Dreame map camera (data/cache/map.json):
`vacuum_position` and `charger_position`, each {"x", "y", "a"}. The response calls the robot one `robot_position`.
"""
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import doradeck_edit as ed
import dreame_sched as ds

FIXTURE = Path(__file__).parent / "fixtures" / "ha_state_sample.json"
SETTINGS = {"url": "http://127.0.0.1:1", "token": "test-token-XYZ-123", "entity": "vacuum.dora_l40"}
VACUUM_PATH = "/api/states/vacuum.dora_l40"
CAMERA_PATH = "/api/states/camera.dora_l40_map"
CAM_ATTRS = {"vacuum_position": {"x": -2902, "y": -862, "a": 216}, "charger_position": {"x": 340, "y": 86, "a": 188}}
KEYS = {"ok", "state", "cleaning_time", "cleaned_area", "robot_position", "robot_angle", "charger_position", "generated_at", "trail"}


def fake_ha(calls, flags):
    """Stands in for ds.ha_get: records every path, serves the fixture state and the camera attributes."""
    def get(path, settings):
        calls.append(path)
        if flags.get("fail"):
            raise OSError("no Home Assistant in this test")
        if flags.get("camera_fail") and path == CAMERA_PATH:
            raise OSError("map camera missing (HTTP 404 in this test)")
        if flags.get("camera_bad_json") and path == CAMERA_PATH:
            raise ValueError("Expecting value: line 1 column 1 (char 0) in this test")
        if "camera_reply" in flags and path == CAMERA_PATH:  # valid JSON that is not a camera object
            return flags["camera_reply"]
        if path == CAMERA_PATH:
            return {"attributes": CAM_ATTRS}
        assert path == VACUUM_PATH, path
        return json.loads(FIXTURE.read_text(encoding="utf-8"))
    return get


def start(tmp_path, monkeypatch, get, fixture=None):
    monkeypatch.setattr(ds, "ha_get", get)
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, fixture, cache_dir=None, snapshot_dir=tmp_path, log_dir=tmp_path)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


def get_json(srv, path="/api/live"):
    port = srv.server_address[1]
    # 127.0.0.1 with a localhost Host header, as tests/test_fixture_offline.py does (no ::1 wait on Windows).
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Host": f"localhost:{port}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def stop(srv):
    srv.shutdown()
    srv.server_close()


def test_live_returns_the_contract_keys_from_the_fixture(tmp_path, monkeypatch):
    calls = []
    srv = start(tmp_path, monkeypatch, fake_ha(calls, {}))
    try:
        status, out = get_json(srv)
    finally:
        stop(srv)
    assert status == 200
    assert set(out) == KEYS
    assert out["ok"] is True
    assert out["state"] == "docked"
    assert out["cleaning_time"] == 0 and out["cleaned_area"] == 0
    assert out["robot_position"] == {"x": -2902, "y": -862}
    assert out["charger_position"] == {"x": 340, "y": 86}
    assert "T" in out["generated_at"]


def test_two_polls_inside_five_seconds_make_one_upstream_read(tmp_path, monkeypatch):
    calls = []
    srv = start(tmp_path, monkeypatch, fake_ha(calls, {}))
    try:
        first = get_json(srv)
        second = get_json(srv)
    finally:
        stop(srv)
    assert first[1]["ok"] is True and second[1]["ok"] is True
    assert calls.count(VACUUM_PATH) == 1
    assert calls.count(CAMERA_PATH) == 1


def test_offline_home_assistant_gives_ok_false_and_the_failure_is_not_cached(tmp_path, monkeypatch):
    calls, flags = [], {"fail": True}
    srv = start(tmp_path, monkeypatch, fake_ha(calls, flags))
    try:
        status, out = get_json(srv)
        assert status == 503 and out["ok"] is False and out.get("error")
        flags["fail"] = False
        status, out = get_json(srv)  # a failure must not poison the cache: this poll reads again
    finally:
        stop(srv)
    assert out["ok"] is True and out["state"] == "docked"
    assert calls.count(VACUUM_PATH) == 2


def test_camera_read_failure_keeps_the_robot_state(tmp_path, monkeypatch):
    calls, flags = [], {"camera_fail": True}
    srv = start(tmp_path, monkeypatch, fake_ha(calls, flags))
    try:
        status, out = get_json(srv)
    finally:
        stop(srv)
    assert CAMERA_PATH in calls
    assert status == 200 and out["ok"] is True
    assert set(out) == KEYS
    assert out["state"] == "docked"
    assert out["robot_position"] is None and out["charger_position"] is None


def test_camera_bad_json_reply_keeps_the_robot_state(tmp_path, monkeypatch):
    calls, flags = [], {"camera_bad_json": True}
    srv = start(tmp_path, monkeypatch, fake_ha(calls, flags))
    try:
        status, out = get_json(srv)
    finally:
        stop(srv)
    assert CAMERA_PATH in calls
    assert status == 200 and out["ok"] is True
    assert set(out) == KEYS
    assert out["state"] == "docked"
    assert out["robot_position"] is None and out["charger_position"] is None


@pytest.mark.parametrize("reply", [[], "x", 5, None, {"attributes": []}])
def test_camera_valid_json_but_not_a_camera_object_keeps_the_robot_state(tmp_path, monkeypatch, reply):
    calls, flags = [], {"camera_reply": reply}
    srv = start(tmp_path, monkeypatch, fake_ha(calls, flags))
    try:
        status, out = get_json(srv)
    finally:
        stop(srv)
    assert CAMERA_PATH in calls
    assert status == 200 and out["ok"] is True
    assert set(out) == KEYS
    assert out["state"] == "docked"
    assert out["robot_position"] is None and out["charger_position"] is None


def test_two_camera_failures_inside_60_seconds_log_one_line(tmp_path, monkeypatch, capsys):
    ed._camera_log_at[0] = None  # the 60 s window is module state: start each test with it closed
    calls, flags = [], {"camera_bad_json": True}
    monkeypatch.setattr(ds, "ha_get", fake_ha(calls, flags))
    ed.live_read(SETTINGS)
    ed.live_read(SETTINGS)
    lines = [ln for ln in capsys.readouterr().err.splitlines() if "live read: map camera failed" in ln]
    assert len(lines) == 1
    assert "ValueError" in lines[0] and "positions null" in lines[0]


def test_vacuum_read_failure_still_gives_503_and_is_not_cached(tmp_path, monkeypatch):
    calls, flags = [], {"fail": True, "camera_fail": True}
    srv = start(tmp_path, monkeypatch, fake_ha(calls, flags))
    try:
        status, out = get_json(srv)
        assert status == 503 and out["ok"] is False
        flags.update(fail=False, camera_fail=False)
        status, out = get_json(srv)
    finally:
        stop(srv)
    assert status == 200 and out["ok"] is True and out["state"] == "docked"
    assert calls.count(VACUUM_PATH) == 2


def test_fixture_mode_answers_with_no_network(tmp_path, monkeypatch):
    def no_network(path, settings):
        raise AssertionError(f"fixture mode made a live call: {path}")
    srv = start(tmp_path, monkeypatch, no_network, fixture=str(FIXTURE))
    try:
        status, out = get_json(srv)
    finally:
        stop(srv)
    assert status == 200 and out["ok"] is True and out["state"] == "docked"
    assert out["robot_position"] is None and out["charger_position"] is None


def test_trail_survives_between_reads_and_ends_with_the_run():
    import doradeck_edit as de
    del de._trail[:]
    a = de.track_trail({"state": "cleaning", "robot_position": {"x": 1, "y": 2}})
    b = de.track_trail({"state": "cleaning", "robot_position": {"x": 1, "y": 2}})  # same point: not added twice
    c = de.track_trail({"state": "cleaning", "robot_position": {"x": 3, "y": 4}})
    assert len(a["trail"]) == 1 and len(b["trail"]) == 1 and c["trail"] == [{"x": 1, "y": 2}, {"x": 3, "y": 4}]
    assert de.track_trail({"state": "docked", "robot_position": None})["trail"] == []
