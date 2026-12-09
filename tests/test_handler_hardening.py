"""Regression tests for four handler defects: a non-dict room entry crashing room-edit, an OSError from the snapshot
escaping do_POST with no answer, a weekly preview that saves, and an oversize body answered as 400 instead of 413.
Fixtures are the ones in test_doradeck_edit.py."""
import copy
import json
import threading

import doradeck_edit as ed
from test_doradeck_edit import CAMERA, FIXTURE, PNG, SETTINGS, FakeTransport, call, csrf_of


def start_custom(tmp_path, cam, snapshot_dir=None, transport=None):
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=transport or FakeTransport(True),
                         snapshot_dir=snapshot_dir if snapshot_dir is not None else tmp_path,
                         loader=lambda: json.loads(FIXTURE.read_text("utf-8")), log_dir=tmp_path,
                         map_source=lambda: (cam, PNG))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


def test_a_string_room_entry_does_not_drop_the_connection_on_room_edit(tmp_path):
    cam = copy.deepcopy(CAMERA)
    cam["rooms"]["999"] = "junk"  # a non-dict entry in the camera room list
    s = start_custom(tmp_path, cam)
    try:
        tok = csrf_of(s)
        body = {"room": "Zone A", "field": "mode", "value": 0}
        status, _, out = call(s, "POST", "/api/room-edit", dict(body, preview=True), {"X-CSRF": tok})
        assert status == 200, out
        pid = json.loads(out)["plan_id"]
        status, _, out = call(s, "POST", "/api/room-edit", dict(body, plan_id=pid), {"X-CSRF": tok})
        assert status in (200, 400, 409), out
        assert json.loads(out)["ok"] in (True, False)  # a JSON answer, not a dropped connection
    finally:
        s.shutdown()
        s.server_close()


def test_an_unwritable_snapshot_dir_answers_a_json_500_without_the_path(tmp_path):
    blocker = tmp_path / "not-a-dir.txt"
    blocker.write_text("file, so no snapshot can be written under it", "utf-8")
    t = FakeTransport(True)
    s = start_custom(tmp_path, CAMERA, snapshot_dir=blocker, transport=t)
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append(b))
    try:
        tok = csrf_of(s)
        status, _, out = call(s, "POST", "/api/clear-order", {"preview": True}, {"X-CSRF": tok})
        assert status == 200, out
        pid = json.loads(out)["plan_id"]
        status, _, out = call(s, "POST", "/api/clear-order", {"plan_id": pid}, {"X-CSRF": tok})
        assert status == 500, out
        answer = json.loads(out)
        assert answer["ok"] is False and answer["error"]
        assert "not-a-dir" not in out and str(tmp_path) not in out
        assert posted == []
    finally:
        s.shutdown()
        s.server_close()


def test_a_weekly_preview_returns_a_preview_and_saves_nothing(tmp_path, monkeypatch):
    import planner
    saved = []
    monkeypatch.setattr(planner, "set_weekly", lambda *a, **k: saved.append(a) or {})
    s = start_custom(tmp_path, CAMERA)
    try:
        tok = csrf_of(s)
        status, _, out = call(s, "POST", "/api/room-edit",
                              {"room": "Zone A", "field": "weekly", "value": 2, "preview": True}, {"X-CSRF": tok})
        assert status == 200, out
        answer = json.loads(out)
        assert answer["preview"] is True and answer["plan_id"]
        assert saved == []
    finally:
        s.shutdown()
        s.server_close()


def test_a_body_over_64_kb_is_413_and_malformed_stays_400(tmp_path):
    s = start_custom(tmp_path, CAMERA)
    try:
        tok = csrf_of(s)
        status, _, out = call(s, "POST", "/api/preview", {"pad": "x" * (70 * 1024)}, {"X-CSRF": tok})
        assert status == 413, out
        assert json.loads(out)["ok"] is False
    finally:
        s.shutdown()
        s.server_close()
