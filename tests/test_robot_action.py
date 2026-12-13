"""Dock, Locate, Pause and Stop: gated like every robot write (preview plan_id, sending on, online, state fits), one service call each."""
import json

import doradeck_edit as ed
from test_doradeck_edit import csrf_of, call
from test_start_clean import _server, _state


def _act(srv, tok, action, plan=None):
    body = {"action": action}
    if plan:
        body["plan_id"] = plan
    else:
        body["preview"] = True
    return call(srv, "POST", "/api/robot-action", body, {"X-CSRF": tok})


def test_each_action_previews_then_sends_one_call_with_only_the_entity(tmp_path):
    for action, robot, path in (("dock", "cleaning", ed.dw.ROBOT_ACTIONS["dock"][0]), ("locate", "docked", ed.dw.ROBOT_ACTIONS["locate"][0]),
                                ("pause", "cleaning", ed.dw.ROBOT_ACTIONS["pause"][0]), ("stop", "paused", ed.dw.ROBOT_ACTIONS["stop"][0])):
        srv, posted = _server(tmp_path, _state(robot))
        try:
            tok = csrf_of(srv)
            status, _, out = _act(srv, tok, action, plan="nope")
            assert status == 400 and posted == []
            status, _, out = _act(srv, tok, action)
            pv = json.loads(out)
            assert status == 200 and pv["preview"] and posted == []
            status, _, out = _act(srv, tok, action, plan=pv["plan_id"])
            assert status == 200 and json.loads(out)["ok"]
            assert posted == [(path, {"entity_id": "vacuum.dora_l40"})]
            assert _act(srv, tok, action, plan=pv["plan_id"])[0] == 400 and len(posted) == 1  # single use
        finally:
            srv.shutdown()
            srv.server_close()


def test_actions_refuse_a_state_they_do_not_fit_and_unknown_actions(tmp_path):
    for action, robot in (("dock", "docked"), ("pause", "docked"), ("stop", "docked"), ("pause", "paused")):
        srv, posted = _server(tmp_path, _state(robot))
        try:
            status, _, out = _act(srv, csrf_of(srv), action)
            assert status == 409 and posted == [], (action, robot)
        finally:
            srv.shutdown()
            srv.server_close()
    srv, posted = _server(tmp_path, _state("cleaning"))
    try:
        assert _act(srv, csrf_of(srv), "self_destruct")[0] == 400 and posted == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_actions_need_sending_on_and_an_online_robot(tmp_path):
    srv, posted = _server(tmp_path, _state("cleaning"), enabled=False)
    try:
        tok = csrf_of(srv)
        pv = json.loads(_act(srv, tok, "stop")[2])
        assert _act(srv, tok, "stop", plan=pv["plan_id"])[0] == 403 and posted == []
    finally:
        srv.shutdown()
        srv.server_close()
    srv, posted = _server(tmp_path, _state("unavailable"))
    try:
        assert _act(srv, csrf_of(srv), "locate")[0] == 409 and posted == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_failed_call_is_reported_and_logged(tmp_path):
    srv, posted = _server(tmp_path, _state("cleaning"))
    def boom(p, b):
        raise OSError("HA down")
    srv.RequestHandlerClass.order_post = staticmethod(boom)
    try:
        tok = csrf_of(srv)
        pv = json.loads(_act(srv, tok, "pause")[2])
        status, _, out = _act(srv, tok, "pause", plan=pv["plan_id"])
        assert status == 409 and "did not" in json.loads(out)["error"]
        assert "FAILED" in (tmp_path / "room-log.log").read_text("utf-8")
    finally:
        srv.shutdown()
        srv.server_close()
