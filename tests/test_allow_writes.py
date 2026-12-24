"""Sending to the robot is opt-in: a config without "allow_writes": true never sends."""
import json
import threading

import doradeck_edit as ed
import dreame_sched as ds
from test_doradeck_edit import FIXTURE, SETTINGS, FakeTransport, call, csrf_of


def _load(tmp_path, data):
    p = tmp_path / "config.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return ds.load_settings(p)


def test_sending_is_off_unless_the_config_says_true(tmp_path):
    assert ds.load_settings(tmp_path / "missing.json")["allow_writes"] is False
    for value in ({}, {"allow_writes": False}, {"allow_writes": "true"}, {"allow_writes": 1}):
        assert _load(tmp_path, value)["allow_writes"] is False, value
    assert _load(tmp_path, {"allow_writes": True})["allow_writes"] is True


def test_the_example_config_ships_with_sending_off():
    example = ds.CONFIG_PATH.with_name("config.example.json")
    assert json.loads(example.read_text("utf-8"))["allow_writes"] is False


def test_a_config_with_sending_off_refuses_every_robot_route(tmp_path):
    posted = []
    state = json.loads(FIXTURE.read_text("utf-8"))
    srv = ed.make_server("127.0.0.1", 0, dict(SETTINGS, allow_writes=False), None, transport=FakeTransport(True),
                         snapshot_dir=tmp_path, loader=lambda: state, log_dir=tmp_path)
    srv.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        headers = {"X-CSRF": csrf_of(srv)}
        for path in ("/api/apply", "/api/clear-order", "/api/map-switch", "/api/start-clean", "/api/robot-action"):
            status, _, out = call(srv, "POST", path, {"confirm": True, "action": "locate"}, headers)
            assert status == 403 and "allow_writes" in json.loads(out)["error"], (path, status, out)
        status, _, out = call(srv, "GET", "/api/state")
        payload = json.loads(out)
        assert payload["writes_enabled"] is False and "allow_writes" in payload["write_block"]
        assert posted == []
    finally:
        srv.shutdown()
        srv.server_close()
