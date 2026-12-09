"""Residual fixes: a failed robot leg after a local room save answers 200 with a plain warning."""
import json
import threading

import planner
import doradeck_edit as ed
import dreame_write as dw
import test_doradeck_edit as tde


def _editor(tmp_path, monkeypatch, robot_error):
    monkeypatch.setattr(planner, "load_config", lambda *a, **k: {"room_settings": {"Zone A": (2, 1)}})
    monkeypatch.setattr(planner, "set_room_setting", lambda name, su, cy, **k: {"Zone A": (su, cy)})

    def refuse(*a, **k):
        raise robot_error
    monkeypatch.setattr(dw, "set_room_cleaning", refuse)
    state = json.loads(tde.FIXTURE.read_text("utf-8"))
    srv = ed.make_server("127.0.0.1", 0, tde.SETTINGS, None, transport=tde.FakeTransport(True), snapshot_dir=tmp_path,
                         loader=lambda: state, log_dir=tmp_path, map_source=lambda: (tde.CAMERA, tde.PNG))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


def _answer_after_failed_robot(tmp_path, monkeypatch, robot_error):
    s = _editor(tmp_path, monkeypatch, robot_error)
    try:
        headers = {"X-CSRF": tde.csrf_of(s)}
        status, _, out = tde.rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "suction", "value": 3}, headers)
        return status, json.loads(out)
    finally:
        s.shutdown()
        s.server_close()


def test_robot_oserror_after_local_save_answers_200_saved_with_a_warning(tmp_path, monkeypatch):
    status, out = _answer_after_failed_robot(tmp_path, monkeypatch, OSError("robot socket gone"))
    assert status == 200, out
    assert out["ok"] is True and out["saved"] is True
    assert out["robot"] is False
    assert isinstance(out.get("warning"), str) and out["warning"].strip()
    assert "robot socket gone" not in out["warning"]


def test_robot_writerefused_after_local_save_answers_200_saved_with_a_warning(tmp_path, monkeypatch):
    status, out = _answer_after_failed_robot(tmp_path, monkeypatch, dw.WriteRefused("the robot refused the change"))
    assert status == 200, out
    assert out["ok"] is True and out["saved"] is True
    assert out["robot"] is False
    assert isinstance(out.get("warning"), str) and out["warning"].strip()
