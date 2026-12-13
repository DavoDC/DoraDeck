"""Overview activity: one read-only Home Assistant history GET, merged into events and day-bar segments."""
import json

import doradeck_edit as ed
import probe
from test_doradeck_edit import call
from test_start_clean import _server, _state

RAW = [[{"entity_id": "vacuum.dora", "state": "docked", "last_changed": "2026-12-13T00:00:00+11:00"},
        {"state": "docked", "last_changed": "2026-12-13T01:00:00+11:00"},
        {"state": "cleaning", "last_changed": "2026-12-13T13:00:00+11:00"},
        {"state": "returning", "last_changed": "2026-12-13T15:25:00+11:00"},
        {"state": "docked", "last_changed": "2026-12-13T15:26:00+11:00"}]]


def test_view_merges_repeats_and_orders():
    v = probe.activity_view(RAW, "2026-12-13T21:00:00+11:00")
    assert [e["state"] for e in v["events"]] == ["docked", "returning", "cleaning", "docked"]
    assert [s["state"] for s in v["segments"]] == ["docked", "cleaning", "returning", "docked"]
    assert v["segments"][-1]["to"] == "2026-12-13T21:00:00+11:00"
    assert probe.activity_view([], "x") == {"events": [], "segments": []}
    assert probe.activity_view(None, "x") == {"events": [], "segments": []}


def test_path_is_one_filtered_get_without_attributes():
    p = probe.activity_path("vacuum.dora", "2026-12-13T00:00:00+11:00")
    assert p.startswith("/api/history/period/2026-12-13T00%3A00%3A00%2B11%3A00?filter_entity_id=vacuum.dora")
    assert p.endswith("&minimal_response&no_attributes")


def test_endpoint_reads_once_then_serves_the_cache(tmp_path, monkeypatch):
    srv, _ = _server(tmp_path, _state())
    srv.RequestHandlerClass.fixture = False
    srv.RequestHandlerClass._activity_cache = None
    gets = []
    monkeypatch.setattr(ed.ds, "ha_get", lambda path, settings: gets.append(path) or RAW)
    for _ in range(2):
        code, _h, body = call(srv, "GET", "/api/activity")
        assert code == 200 and json.loads(body)["events"][0]["state"] == "docked"
    assert len(gets) == 1
    srv.shutdown()


def test_endpoint_failure_is_503_not_a_crash(tmp_path, monkeypatch):
    srv, _ = _server(tmp_path, _state())
    srv.RequestHandlerClass.fixture = False
    srv.RequestHandlerClass._activity_cache = None
    def boom(path, settings):
        raise OSError("down")
    monkeypatch.setattr(ed.ds, "ha_get", boom)
    assert call(srv, "GET", "/api/activity")[0] == 503
    srv.shutdown()
