"""Write guards the other write tests did not pin.

a. The robot-write endpoints refuse with 409, and send nothing, while another write holds the lock.
b. A task whose id is already on the robot is refused before any send.
c. An unknown delete mode is refused before any send.
d. The collector keeps only the newest run files and cuts the event log past its cap, keeping the newest line.
e. The tailnet guard refuses a Host with an extra port and a bracketed host missing its closing bracket.
f. A non-number room id is refused with a plain message before any snapshot or post.

Fake transports, servers and posts only: nothing reaches Home Assistant or a robot.
"""
import json
import threading

import pytest

import collector as co
import doradeck_edit as ed
import dreame_write as dw
import tailnet_guard as tg
from test_doradeck_edit import CAMERA, DRAFT, PNG, SAVED_KEY, FakeTransport, call, csrf_of, reviewed, start
from test_start_clean import _server, _state

FIXTURE_SETTINGS = {"url": "http://127.0.0.1:1", "token": "test-token-XYZ-123", "entity": "vacuum.dora_l40"}
EXISTING = "5-1-13:00-1111111-1-1-0-0-1124208898,1124208907;12-1-14:00-1000000-1-1-0-0-1124143370"
OWNER = "you@example.com"
TAIL_IP = "100.64.0.2"
SERVE_HOST = "dora.example.ts.net"


# ---- a. the lock -------------------------------------------------------------------------------

def _plan(srv, tok, path, body):
    status, _, out = call(srv, "POST", path, dict(body, preview=True), {"X-CSRF": tok})
    assert status == 200, out
    return json.loads(out)["plan_id"]


def _ordinary(tmp_path, path, body):
    srv, posted = _server(tmp_path, _state("docked"))
    tok = csrf_of(srv)
    return srv, posted, path, dict(body, plan_id=_plan(srv, tok, path, body)), tok


def _apply(tmp_path):
    t = FakeTransport(True)
    t.live = EXISTING  # the robot's own list is readable, so the request reaches the lock
    srv = start(tmp_path, transport=t)
    tok, pid = reviewed(srv)
    return srv, t.sent, "/api/apply", dict(DRAFT, confirm=True, plan_id=pid), tok


def _map_switch(tmp_path):
    floors = [{"key": "current", "name": "Down", "active": True}, {"key": SAVED_KEY, "name": "Up", "active": False, "map_id": 13}]
    state = _state("docked")
    t = FakeTransport(True)
    t.live = ""  # an empty but readable schedule: no Home Assistant fallback read
    srv = ed.make_server("127.0.0.1", 0, FIXTURE_SETTINGS, None, transport=t, snapshot_dir=tmp_path,
                         loader=lambda: state, log_dir=tmp_path, map_source=lambda: (CAMERA, PNG),
                         maps_source=lambda: floors, saved_source=lambda k: (CAMERA, PNG))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    posted = []
    srv.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    tok = csrf_of(srv)
    body = {"key": SAVED_KEY}
    return srv, posted, "/api/map-switch", dict(body, plan_id=_plan(srv, tok, "/api/map-switch", body)), tok


CASES = {
    "apply": _apply,
    "map-switch": _map_switch,
    "clear-order": lambda p: _ordinary(p, "/api/clear-order", {}),
    "order-by-frequency": lambda p: _ordinary(p, "/api/order-by-frequency", {}),
    "start-clean": lambda p: _ordinary(p, "/api/start-clean", {"rooms": ["Zone A", "Zone B"]}),
    "robot-action": lambda p: _ordinary(p, "/api/robot-action", {"action": "locate"}),
}


@pytest.mark.parametrize("endpoint", sorted(CASES))
def test_a_robot_write_is_refused_with_409_and_sends_nothing_while_another_write_holds_the_lock(tmp_path, endpoint):
    srv, sent, path, body, tok = CASES[endpoint](tmp_path)
    try:
        lock = srv.RequestHandlerClass.write_lock
        assert lock.acquire(blocking=False)
        try:
            status, _, out = call(srv, "POST", path, body, {"X-CSRF": tok})
        finally:
            lock.release()
        assert status == 409 and "Another write is running" in out, (status, out)  # reached the lock, not an earlier gate
        assert sent == []
    finally:
        srv.shutdown()
        srv.server_close()


# ---- b and c. the dreame_write batch ------------------------------------------------------------

def test_b_adding_a_task_whose_id_is_already_on_the_robot_is_refused_and_nothing_is_sent(tmp_path):
    t = FakeTransport(EXISTING)
    with pytest.raises(dw.WriteRefused, match="already on the robot"):
        dw.apply_changes(["5-1-14:00-0100000-1-1-0-0-1124143369"], [], EXISTING, t, snapshot_dir=tmp_path)
    assert t.sent == []


def test_c_an_unknown_delete_mode_is_refused_and_nothing_is_sent(tmp_path):
    t = FakeTransport(EXISTING)
    with pytest.raises(dw.WriteRefused, match="unknown delete mode"):
        dw.apply_changes([], [12], EXISTING, t, snapshot_dir=tmp_path, delete_mode="bogus")
    assert t.sent == []


# ---- d. collector caps -------------------------------------------------------------------------

def test_d_prune_keeps_the_newest_run_files_by_number_and_removes_the_oldest(tmp_path, monkeypatch):
    monkeypatch.setattr(co, "RUNS_KEEP", 3)
    runs = tmp_path / "collect" / "runs"
    runs.mkdir(parents=True)
    for start_time in (99, 100, 200, 300, 400):  # 99 sorts after 400 as text, so a text sort would keep the wrong file
        (runs / f"{start_time}.json").write_text("{}", encoding="utf-8")
    co.Collector(tmp_path, "vacuum.dora_l40")._prune()
    assert sorted(p.name for p in runs.iterdir()) == ["200.json", "300.json", "400.json"]


def test_d_event_log_past_its_cap_is_cut_and_keeps_the_newest_line(tmp_path, monkeypatch):
    monkeypatch.setattr(co, "EVENTS_MAX", 400)
    c = co.Collector(tmp_path, "vacuum.dora_l40")
    for t in range(1, 41):
        c._event(t, {"state": "cleaning", "floor": "UpperMap", "battery": 90, "error": None})
    f = tmp_path / "collect" / "events.jsonl"
    lines = f.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[-1])["t"] == 40  # the newest event survives the cut
    assert json.loads(lines[0])["t"] > 1  # the oldest lines were dropped
    assert f.stat().st_size <= 400


# ---- e. tailnet Host shapes --------------------------------------------------------------------

def _serve(host):
    """The owner's valid tailscale serve headers, with only the Host varied."""
    return {"Host": host, "X-Forwarded-For": TAIL_IP, "Tailscale-User-Login": OWNER}


def test_e_a_host_with_an_extra_port_or_a_bracket_missing_its_close_is_refused():
    assert tg.classify(_serve(f"{SERVE_HOST}:8478"), "127.0.0.1", [OWNER], 8478) == "tailnet"  # the valid shape still passes
    assert tg.classify(_serve(f"{SERVE_HOST}:8478:9"), "127.0.0.1", [OWNER], 8478) is None
    assert tg.classify(_serve("[fd7a:115c:a1e0::2:8478"), "127.0.0.1", [OWNER], 8478) is None


# ---- f. the room id bug ------------------------------------------------------------------------

@pytest.mark.parametrize("bad_id", ["kitchen", None, []])
def test_f_a_non_number_room_id_is_refused_plainly_before_any_snapshot_or_post(tmp_path, bad_id):
    posted = []
    with pytest.raises(dw.WriteRefused, match="room numbers") as e:
        dw.set_cleaning_sequence(FIXTURE_SETTINGS, [1, bad_id], {}, snapshot_dir=tmp_path,
                                 post=lambda p, b: posted.append((p, b)))
    assert posted == []
    assert list(tmp_path.iterdir()) == []  # no undo record was written either
    assert "nothing was changed or sent" in str(e.value)
