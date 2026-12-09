"""Malformed source replies must answer JSON, never drop the connection: a map camera whose attributes are a list, a map
picture that is not a PNG, a Home Assistant state that is valid JSON but not an object, and a missing token (SystemExit).
Fixtures are the ones in test_doradeck_edit.py and test_handler_hardening.py."""
import json
import threading

import pytest

import doradeck_edit as ed
import doradeck_web as dw
from test_doradeck_edit import CAMERA, FIXTURE, PNG, SETTINGS, FakeTransport, call


def start(tmp_path, loader=None, map_source=None):
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=FakeTransport(True), snapshot_dir=tmp_path,
                         loader=loader, log_dir=tmp_path, map_source=map_source)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


def fixture_loader():
    return lambda: json.loads(FIXTURE.read_text("utf-8"))


def test_a_map_camera_with_list_attributes_answers_available_false(tmp_path):
    s = start(tmp_path, loader=fixture_loader(), map_source=lambda: ([1, 2, 3], PNG))
    try:
        status, _, out = call(s, "GET", "/api/map")
        assert status == 200, out
        answer = json.loads(out)
        assert answer["available"] is False and answer["rooms"] == []
    finally:
        s.shutdown()
        s.server_close()


def test_a_map_picture_that_is_not_a_png_answers_a_json_error(tmp_path):
    garbage = b"this reply from the camera proxy is not a picture at all"
    s = start(tmp_path, loader=fixture_loader(), map_source=lambda: (CAMERA, garbage))
    try:
        status, _, out = call(s, "GET", "/api/map")
        assert status in (200, 502), out
        assert json.loads(out)["available"] is False
        status, _, out = call(s, "GET", "/api/map.png")
        assert status == 502, out
        assert json.loads(out)["ok"] is False
    finally:
        s.shutdown()
        s.server_close()


@pytest.mark.parametrize("reply", [[], None])
def test_a_state_that_is_valid_json_but_not_an_object_answers_a_json_503(tmp_path, monkeypatch, reply):
    monkeypatch.setattr(dw.ds, "ha_get", lambda path, settings: reply)
    s = start(tmp_path, loader=None)
    try:
        status, _, out = call(s, "GET", "/api/state")
        assert status == 503, out
        answer = json.loads(out)
        assert answer["ok"] is False and answer["error"]
    finally:
        s.shutdown()
        s.server_close()


def test_a_missing_token_systemexit_answers_a_json_503_on_state(tmp_path):
    def no_token():
        raise SystemExit("ha token missing")
    s = start(tmp_path, loader=no_token)
    try:
        status, _, out = call(s, "GET", "/api/state")
        assert status == 503, out
        answer = json.loads(out)
        assert answer["ok"] is False and answer["error"] == "Home Assistant token missing"
    finally:
        s.shutdown()
        s.server_close()


def test_a_missing_token_systemexit_answers_a_json_503_on_map(tmp_path):
    def no_token():
        raise SystemExit("ha token missing")
    s = start(tmp_path, loader=fixture_loader(), map_source=no_token)
    try:
        status, _, out = call(s, "GET", "/api/map")
        assert status == 503, out
        answer = json.loads(out)
        assert answer["ok"] is False and answer["error"] == "Home Assistant token missing"
    finally:
        s.shutdown()
        s.server_close()
