"""Editor safety, part B: an unreadable room map sends nothing, a failed room write is logged, a non-ASCII CSRF header is a plain 403."""
import json
import re
import threading
from pathlib import Path

import doradeck_edit as ed

FIXTURE = Path(__file__).parent / "fixtures" / "ha_state_sample.json"
SETTINGS = {"url": "http://127.0.0.1:1", "token": "test-token-XYZ-123", "entity": "vacuum.dora_l40"}


class FakeTransport:
    def __init__(self, enabled):
        self.ENABLED = enabled
        self.sent = []
        self.state = None
        self.live = None

    def send(self, value):
        self.sent.append(value)

    def delete(self, task_id):
        raise AssertionError("omit mode must not call the delete action")

    def read(self):
        if self.sent:
            return self.sent[-1]
        if self.live is None:
            raise RuntimeError("robot read unavailable")
        return self.live


def start_room(tmp_path, monkeypatch, map_source, pair=(2, 1), saved=None):
    import planner
    monkeypatch.setattr(planner, "load_config", lambda *a, **k: {"room_settings": {"Zone A": pair} if pair else {}})
    monkeypatch.setattr(planner, "set_room_setting",
                        lambda name, su, cy, **k: (saved if saved is not None else {}).update({name: (su, cy)}) or saved)
    state = json.loads(FIXTURE.read_text("utf-8"))
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=FakeTransport(True), snapshot_dir=tmp_path,
                         loader=lambda: state, log_dir=tmp_path, map_source=map_source)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


def call(s, method, path, body=None, headers=None, host=None):
    port = s.server_address[1]
    h = {"Host": host or f"localhost:{port}"}
    h.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    import urllib.error
    import urllib.request
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


def rcall(s, method, path, body=None, headers=None):
    """A robot-bound edit the way the page sends it: preview first (gets the plan_id), then the confirmed call."""
    status, hdrs, out = call(s, method, path, dict(body or {}, preview=True), headers)
    if status != 200:
        return status, hdrs, out
    return call(s, method, path, dict(body or {}, plan_id=json.loads(out)["plan_id"]), headers)


def csrf_of(s):
    status, _, body = call(s, "GET", "/")
    assert status == 200
    return re.search(r'name="csrf" content="([^"]+)"', body).group(1)


def unreadable_map():
    raise RuntimeError("camera map down")


def readable_map():
    return ({"rooms": {"2": {"name": "Zone A", "order": 1}}}, b"\x89PNG\r\n\x1a\n")


def stop(s):
    s.shutdown()
    s.server_close()


def test_room_edit_refuses_before_any_send_when_the_room_map_is_unreadable(tmp_path, monkeypatch):
    s = start_room(tmp_path, monkeypatch, unreadable_map)
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        tok = csrf_of(s)
        for field, value in (("mode", 0), ("order", 1)):
            status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": field, "value": value}, {"X-CSRF": tok})
            assert status == 400, (field, status, out)
            assert "not on the robot map" in json.loads(out)["error"], (field, out)
        assert posted == []
    finally:
        stop(s)


def test_a_non_ascii_csrf_header_gets_the_same_403_as_a_wrong_token(tmp_path, monkeypatch):
    s = start_room(tmp_path, monkeypatch, readable_map)
    try:
        wrong = call(s, "POST", "/api/preview", {"preview": True}, {"X-CSRF": "not-the-token"})
        odd = call(s, "POST", "/api/preview", {"preview": True}, {"X-CSRF": "tokén"})  # latin-1 on the wire, str on the server
        assert wrong[0] == 403 and odd[0] == wrong[0], (wrong[0], odd[0])
        assert odd[2] == wrong[2]
    finally:
        stop(s)


def test_a_failed_room_mode_write_leaves_a_failed_line_in_the_room_log(tmp_path, monkeypatch):
    s = start_room(tmp_path, monkeypatch, readable_map)

    def boom(*a, **k):  # an unexpected error, not a WriteRefused: the robot layer does not wrap it
        raise RuntimeError("socket reset")
    monkeypatch.setattr(ed.dw, "set_room_cleaning", boom)
    try:
        tok = csrf_of(s)
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "mode", "value": 0}, {"X-CSRF": tok})
        assert status == 500, out
        log = (tmp_path / "room-log.log").read_text("utf-8")
        assert "FAILED" in log and "room='Zone A'" in log and "socket reset" in log
    finally:
        stop(s)


def test_a_failed_room_suction_write_leaves_a_failed_line_in_the_room_log(tmp_path, monkeypatch):
    s = start_room(tmp_path, monkeypatch, readable_map, pair=(2, 3), saved={})

    def boom(*a, **k):  # an unexpected error, not a WriteRefused: the robot layer does not wrap it
        raise RuntimeError("socket reset")
    monkeypatch.setattr(ed.dw, "set_room_cleaning", boom)
    try:
        tok = csrf_of(s)
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "suction", "value": 3}, {"X-CSRF": tok})
        assert status == 200 and json.loads(out)["robot"] is False, out
        log = (tmp_path / "room-log.log").read_text("utf-8")
        assert "FAILED" in log and "room='Zone A'" in log and "socket reset" in log
    finally:
        stop(s)
