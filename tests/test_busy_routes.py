"""Busy lock on every robot-write route, plus the other write guards the existing write tests do not pin.

1. Each write route answers 409 and sends nothing while another write holds the lock.
2. A task whose id is already on the robot is refused before any send.
3. An unknown delete mode is refused before any send.
4. Run records and the event log keep only the newest entries.
5. A malformed Host header is refused on GET and POST.

Fakes only (the transports, posts and servers of the existing tests): nothing reaches Home Assistant or a robot.
"""
import json

import pytest

import collector as co
import dreame_write as dw
from test_doradeck_edit import CAMERA, FakeTransport, PNG, call, csrf_of, start, start_mode, start_setting
from test_write_guard_gaps import _apply, _map_switch, _ordinary, _plan

EXISTING = "5-1-13:00-1111111-1-1-0-0-1124208898,1124208907;12-1-14:00-1000000-1-1-0-0-1124143370"
ZONE = "Zone A"


# ---- 1. the busy lock, one case per write route ------------------------------------------------

def _room_edit(field, value):
    def build(tmp_path, monkeypatch):
        s = start_mode(tmp_path, monkeypatch)
        sent = []
        s.RequestHandlerClass.order_post = staticmethod(lambda p, b: sent.append((p, b)))
        tok = csrf_of(s)
        body = {"room": ZONE, "field": field, "value": value}
        return s, sent, "/api/room-edit", dict(body, plan_id=_plan(s, tok, "/api/room-edit", body)), tok
    return build


def _no_monkeypatch(builder):
    return lambda tmp_path, monkeypatch: builder(tmp_path)


WRITE_ROUTES = {
    "apply": _no_monkeypatch(_apply),
    "map-switch": _no_monkeypatch(_map_switch),
    "clear-order": _no_monkeypatch(lambda p: _ordinary(p, "/api/clear-order", {})),
    "order-by-frequency": _no_monkeypatch(lambda p: _ordinary(p, "/api/order-by-frequency", {})),
    "start-clean": _no_monkeypatch(lambda p: _ordinary(p, "/api/start-clean", {"rooms": [ZONE]})),
    "robot-action": _no_monkeypatch(lambda p: _ordinary(p, "/api/robot-action", {"action": "locate"})),
    "room-edit-mode": _room_edit("mode", 0),
    "room-edit-order": _room_edit("order", 1),
}


@pytest.mark.parametrize("route", sorted(WRITE_ROUTES))
def test_busy_lock_refuses_the_write_with_409_and_sends_nothing(tmp_path, monkeypatch, route):
    srv, sent, path, body, tok = WRITE_ROUTES[route](tmp_path, monkeypatch)
    try:
        lock = srv.RequestHandlerClass.write_lock
        assert lock.acquire(blocking=False)
        try:
            status, _, out = call(srv, "POST", path, body, {"X-CSRF": tok})
        finally:
            lock.release()
        assert status == 409 and "Another write is running" in out, (status, out)
        assert sent == []
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("field,value,pair", [("suction", 3, (3, 3)), ("cycles", 2, (2, 2))])
def test_room_setting_edit_with_the_lock_held_saves_locally_warns_and_sends_nothing(tmp_path, monkeypatch, field, value, pair):
    s, saved = start_setting(tmp_path, monkeypatch, (2, 3))  # both values known, so the robot write is the one refused
    sent = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: sent.append((p, b)))
    tok = csrf_of(s)
    body = {"room": ZONE, "field": field, "value": value}
    try:
        plan_id = _plan(s, tok, "/api/room-edit", body)  # the preview step; the lock is not taken yet
        lock = s.RequestHandlerClass.write_lock
        assert lock.acquire(blocking=False)
        try:
            status, _, out = call(s, "POST", "/api/room-edit", dict(body, plan_id=plan_id), {"X-CSRF": tok})
        finally:
            if lock.locked():  # a handler that wrongly took and freed the lock must fail on its assertions, not here
                lock.release()
        body = json.loads(out)
        assert status == 200, (status, out)
        assert body["saved"] is True and body["robot"] is False
        assert saved == {ZONE: pair}, saved  # the local save really happened, with the merged pair
        assert (body["suction"], body["cycles"]) == pair
        assert "another write is running" in body["warning"].lower(), body
        assert sent == []
    finally:
        s.shutdown()
        s.server_close()


# ---- 2. an id already on the robot ------------------------------------------------------------

def test_adding_a_task_whose_id_is_already_on_the_robot_is_refused_before_any_send(tmp_path):
    t = FakeTransport(EXISTING)
    with pytest.raises(dw.WriteRefused, match="already on the robot"):
        dw.apply_changes(["5-1-14:00-0100000-1-1-0-0-1124143370"], [], EXISTING, t, snapshot_dir=tmp_path)
    assert t.sent == []
    assert list(tmp_path.iterdir()) == []  # refused before the undo record is written


# ---- 3. unknown delete mode -------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["bogus", "", "OMIT", None])
def test_unknown_delete_mode_is_refused_before_any_send(tmp_path, mode):
    t = FakeTransport(EXISTING)
    with pytest.raises(dw.WriteRefused, match="unknown delete mode"):
        dw.apply_changes([], [12], EXISTING, t, snapshot_dir=tmp_path, delete_mode=mode)
    assert t.sent == []


# ---- 4. pruning keeps only the newest ---------------------------------------------------------

def test_run_records_prune_keeps_the_highest_numbered_files(tmp_path, monkeypatch):
    monkeypatch.setattr(co, "RUNS_KEEP", 3)
    runs = tmp_path / "collect" / "runs"
    runs.mkdir(parents=True)
    for start_time in (5, 99, 100, 250, 1000, 999):  # numeric order, not text order, decides the newest
        (runs / f"{start_time}.json").write_text("{}", encoding="utf-8")
    co.Collector(tmp_path, "vacuum.dora_l40")._prune()
    assert sorted(int(p.stem) for p in runs.iterdir()) == [250, 999, 1000]


def test_event_log_past_its_cap_keeps_one_contiguous_run_ending_at_the_newest_event(tmp_path, monkeypatch):
    monkeypatch.setattr(co, "EVENTS_MAX", 400)
    c = co.Collector(tmp_path, "vacuum.dora_l40")
    for t in range(1, 61):
        c._event(t, {"state": "cleaning", "floor": "UpperMap", "battery": 90, "error": None})
    f = tmp_path / "collect" / "events.jsonl"
    stamps = [json.loads(line)["t"] for line in f.read_text(encoding="utf-8").splitlines()]
    assert stamps[-1] == 60
    assert stamps[0] > 1
    assert stamps == list(range(stamps[0], 61))
    assert f.stat().st_size <= 400


# ---- 5. malformed Host header -----------------------------------------------------------------

BAD_HOSTS = [
    "localhost:{port}:9",    # two colons
    "localhost:{port}x",     # port with a letter
    "[::1:{port}",           # bracket never closed
    "localhost",             # no port on a loopback page
    "localhost:{port}:",     # trailing colon
]


@pytest.fixture
def host_srv(tmp_path):
    s = start(tmp_path, fixture=None, transport=FakeTransport(False))
    yield s
    s.shutdown()
    s.server_close()


def test_a_well_formed_host_is_still_served(host_srv):
    status, _, _ = call(host_srv, "GET", "/", host=f"localhost:{host_srv.server_address[1]}")
    assert status == 200


@pytest.mark.parametrize("template", BAD_HOSTS)
def test_a_malformed_host_is_refused_on_get_and_post_and_nothing_is_posted(host_srv, template):
    port = host_srv.server_address[1]
    host = template.format(port=port)
    posted = []
    host_srv.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    tok = csrf_of(host_srv)
    status, _, _ = call(host_srv, "GET", "/", host=host)
    assert status == 403, host
    status, _, _ = call(host_srv, "POST", "/api/room-edit", {"room": ZONE, "field": "mode", "value": 0},
                        {"X-CSRF": tok}, host=host)
    assert status == 403, host
    assert posted == []
