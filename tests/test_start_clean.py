"""Starting a clean from the Map tab: gated like every robot write (preview plan_id, docked, sending on), one service call."""
import json
import threading
from pathlib import Path

import doradeck_edit as ed
from test_doradeck_edit import CAMERA, FIXTURE, PNG, SETTINGS, FakeTransport, call, csrf_of


def _server(tmp_path, state, enabled=True):
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=FakeTransport(enabled), snapshot_dir=tmp_path,
                         loader=lambda: state, log_dir=tmp_path, map_source=lambda: (CAMERA, PNG))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    posted = []
    srv.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    return srv, posted


def _state(robot="docked"):
    st = json.loads(FIXTURE.read_text("utf-8"))
    st["state"] = robot
    return st


def _start(srv, tok, rooms, plan=None):
    body = {"rooms": rooms}
    if plan:
        body["plan_id"] = plan
    else:
        body["preview"] = True
    return call(srv, "POST", "/api/start-clean", body, {"X-CSRF": tok})


def test_start_clean_needs_a_preview_then_sends_only_the_chosen_room_ids(tmp_path):
    srv, posted = _server(tmp_path, _state())
    try:
        tok = csrf_of(srv)
        status, _, out = _start(srv, tok, ["Zone A", "Zone B"], plan="nope")
        assert status == 400 and posted == []  # no preview, no plan_id: refused, nothing sent
        status, _, out = _start(srv, tok, ["Zone A", "Zone B"])
        pv = json.loads(out)
        assert status == 200 and pv["preview"] and "Zone A" in pv["summary"] and "leave the dock" in pv["summary"] and posted == []
        status, _, out = _start(srv, tok, ["Zone A", "Zone B"], plan=pv["plan_id"])
        assert status == 200 and json.loads(out)["ok"]
        assert posted == [(ed.dw.CLEAN_SEGMENT_SERVICE, {"entity_id": "vacuum.dora_l40", "segments": [2, 9]})]
        line = (tmp_path / "room-log.log").read_text("utf-8")
        assert "field=start" in line and "ok" in line
        status, _, _ = _start(srv, tok, ["Zone A", "Zone B"], plan=pv["plan_id"])
        assert status == 400 and len(posted) == 1  # the plan_id is single use
    finally:
        srv.shutdown()
        srv.server_close()


def test_start_clean_refuses_unknown_rooms_empty_lists_and_a_robot_that_is_not_docked(tmp_path):
    state = _state()
    srv, posted = _server(tmp_path, state)
    try:
        tok = csrf_of(srv)
        for bad in ([], ["Zone A", "Zone A"], ["No such room"], "Zone A", [1], ["Zone %d" % i for i in range(40)]):
            status, _, _ = _start(srv, tok, bad)
            assert status == 400, bad
        pv = json.loads(_start(srv, tok, ["Zone A"])[2])
        state["state"] = "cleaning"
        status, _, out = _start(srv, tok, ["Zone A"], plan=pv["plan_id"])
        assert status == 409 and "docked" in json.loads(out)["error"] and posted == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_start_clean_does_nothing_when_sending_is_off(tmp_path):
    srv, posted = _server(tmp_path, _state(), enabled=False)
    try:
        tok = csrf_of(srv)
        pv = json.loads(_start(srv, tok, ["Zone A"])[2])
        status, _, _ = _start(srv, tok, ["Zone A"], plan=pv["plan_id"])
        assert status == 403 and posted == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_start_clean_robot_failure_answers_409_and_logs_failed(tmp_path):
    srv, _ = _server(tmp_path, _state())

    def boom(path, body):
        raise OSError("down")
    srv.RequestHandlerClass.order_post = staticmethod(boom)
    try:
        tok = csrf_of(srv)
        pv = json.loads(_start(srv, tok, ["Zone A"])[2])
        status, _, out = _start(srv, tok, ["Zone A"], plan=pv["plan_id"])
        assert status == 409 and "did not start" in json.loads(out)["error"]
        assert "FAILED" in (tmp_path / "room-log.log").read_text("utf-8")
    finally:
        srv.shutdown()
        srv.server_close()


def test_clean_segment_refuses_bad_ids_before_posting():
    import pytest
    for bad in ([], [0], [True], ["2"], [2, 2], list(range(1, 40))):
        posted = []
        with pytest.raises(ed.dw.WriteRefused):
            ed.dw.clean_segments(SETTINGS, bad, post=lambda p, b: posted.append(b))
        assert posted == []
