"""A robot read that fell back to the lagging HA attribute is visible: logged, recorded, reported as unknown."""
import json

import dreame_write as w
from test_doradeck_edit import DRAFT, FakeTransport, call, csrf_of, start
from test_dreame_write import EXISTING, NEW, FakeTransport2


def _container(monkeypatch, robot_ok):
    monkeypatch.setattr(w.ContainerTransport, "ENABLED", True)
    good = json.dumps([{"value": EXISTING}])

    def fake_run(self, mode, value=None):
        if robot_ok:
            return good
        raise RuntimeError("docker down")
    monkeypatch.setattr(w.ContainerTransport, "_run", fake_run)
    monkeypatch.setattr(w.ds, "load_settings", lambda: {"entity": "vacuum.x"})
    monkeypatch.setattr(w.ds, "ha_get", lambda path, s: {"attributes": {"schedule": EXISTING}})
    return w.ContainerTransport()


def test_read_records_robot_source(monkeypatch):
    t = _container(monkeypatch, True)
    assert t.read() == EXISTING and t.last_read_source == "robot"


def test_read_fallback_is_logged_and_recorded(monkeypatch, capsys):
    t = _container(monkeypatch, False)
    assert t.read() and t.last_read_source == "ha"
    assert "falling back" in capsys.readouterr().err


def test_result_is_verified_unknown_when_readback_came_from_ha(tmp_path):
    class HaRead(FakeTransport2):
        last_read_source = "ha"
    r = w.apply_changes([NEW], [], EXISTING, HaRead(EXISTING + ";" + NEW), snapshot_dir=tmp_path)
    assert r["verified"] is True and r["verified_unknown"] is True


def test_result_is_not_unknown_when_readback_came_from_the_robot(tmp_path):
    class RobotRead(FakeTransport2):
        last_read_source = "robot"
    r = w.apply_changes([NEW], [], EXISTING, RobotRead(EXISTING + ";" + NEW), snapshot_dir=tmp_path)
    assert not r.get("verified_unknown")


def test_preview_source_is_ha_when_the_transport_read_fell_back(tmp_path):
    class Fallback(FakeTransport):
        last_read_source = "ha"
    t = Fallback(True)
    t.live = "7-1-06:00-1111111-1-1-0-0-0"
    s = start(tmp_path, transport=t)
    try:
        pv = json.loads(call(s, "POST", "/api/preview", DRAFT, {"X-CSRF": csrf_of(s)})[2])
        assert pv["ok"] and pv["source"] == "ha"
    finally:
        s.shutdown()
        s.server_close()
