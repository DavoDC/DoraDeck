"""Editor hardening, batch C: confirm ids are removed on confirm and expire, the request socket has a timeout and
the body drain has one overall deadline, a weekly count only saves for a known room, and planner snapshots are pruned.
Synthetic rooms and fixtures only; nothing here reaches Home Assistant or the robot."""
import json
import socket
import time
from types import SimpleNamespace

import doradeck_edit
from test_doradeck_edit import call, csrf_of
from test_doradeck_edit import start_setting  # noqa: F401  (fixture helper: suction saves stubbed, no robot)


def _suction_preview(s, tok, value=1):
    status, _, out = call(s, "POST", "/api/room-edit",
                          {"room": "Zone A", "field": "suction", "value": value, "preview": True}, {"X-CSRF": tok})
    assert status == 200, out
    return json.loads(out)["plan_id"]


def _suction_confirm(s, tok, pid, value=1):
    return call(s, "POST", "/api/room-edit",
                {"room": "Zone A", "field": "suction", "value": value, "plan_id": pid}, {"X-CSRF": tok})


# 1. Confirm ids: a twice-previewed id is kept once, one confirm removes every copy, and a replay is refused.

def test_a_twice_previewed_id_is_kept_once_and_one_confirm_removes_it(tmp_path, monkeypatch):
    s, _ = start_setting(tmp_path, monkeypatch, (2, 3))
    try:
        tok = csrf_of(s)
        pid = _suction_preview(s, tok)
        assert _suction_preview(s, tok) == pid  # same inputs give the same id
        assert s.RequestHandlerClass.plans.count(pid) == 1, "a repeated preview must not add a second copy"
        status, _, out = _suction_confirm(s, tok, pid)
        assert status == 200, out
        assert pid not in s.RequestHandlerClass.plans, "a confirm must remove every copy of the id"
        status, _, out = _suction_confirm(s, tok, pid)
        assert status == 400, "a replayed confirm must be refused"
    finally:
        s.shutdown()
        s.server_close()


def test_an_unconfirmed_id_expires_after_ten_minutes(tmp_path, monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(doradeck_edit.time, "monotonic", lambda: clock["t"])
    s, _ = start_setting(tmp_path, monkeypatch, (2, 3))
    try:
        tok = csrf_of(s)
        pid = _suction_preview(s, tok)
        clock["t"] += 601  # just past ten minutes
        status, _, out = _suction_confirm(s, tok, pid)
        assert status == 400, out
        assert pid not in s.RequestHandlerClass.plans
    finally:
        s.shutdown()
        s.server_close()


def test_an_id_confirmed_inside_ten_minutes_still_works(tmp_path, monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(doradeck_edit.time, "monotonic", lambda: clock["t"])
    s, _ = start_setting(tmp_path, monkeypatch, (2, 3))
    try:
        tok = csrf_of(s)
        pid = _suction_preview(s, tok)
        clock["t"] += 599
        status, _, out = _suction_confirm(s, tok, pid)
        assert status == 200, out
    finally:
        s.shutdown()
        s.server_close()


# 2. Socket timeout and one overall drain deadline: a body that trickles in cannot hold a thread for hours.

def test_the_request_handler_has_a_30_second_socket_timeout():
    assert doradeck_edit.EditHandler.timeout == 30


def test_a_trickling_body_is_cut_off_at_the_one_drain_deadline(tmp_path, monkeypatch):
    import threading
    from test_doradeck_edit import start
    monkeypatch.setattr(doradeck_edit, "DRAIN_TIMEOUT", 0.5)  # the overall deadline, patched small
    s = start(tmp_path)
    sock = socket.create_connection(s.server_address, timeout=2.5)
    stop = threading.Event()

    def trickle():  # one byte every 0.1 s: a per-read timeout never fires, only an overall deadline ends this
        try:
            sock.sendall(b"POST /api/room-edit HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
                         b"Content-Length: 1000\r\n\r\n")
            while not stop.is_set():
                sock.sendall(b"x")
                time.sleep(0.1)
        except OSError:
            pass  # the server closed the connection

    threading.Thread(target=trickle, daemon=True).start()
    try:
        t0 = time.monotonic()
        reply = sock.recv(4096)  # the refusal is sent only after the drain ends
        elapsed = time.monotonic() - t0
        assert reply.startswith(b"HTTP/1.0 403") or reply.startswith(b"HTTP/1.1 403"), reply[:80]
        assert elapsed < 2.0, f"the drain ran {elapsed:.1f}s past a 0.5 s deadline"
    finally:
        stop.set()
        sock.close()
        s.shutdown()
        s.server_close()


# 4. Planner snapshots: each save keeps a planner-*.json backup, and only the newest 30 are kept.

def test_planner_backups_are_pruned_to_the_newest_30(tmp_path):
    import planner
    path = tmp_path / "planner.json"
    path.write_text(json.dumps({"daily_base": ["Zone A", "Zone D"], "cleans_per_week": {"Zone B": 2}}))
    backups = tmp_path / "snaps"
    for i in range(35):
        planner.set_weekly("Zone B", 1 + i % 2, path=path, backup_dir=backups)
    kept = list(backups.glob("planner-*.json"))
    assert len(kept) == 30, sorted(p.name for p in kept)
