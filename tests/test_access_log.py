"""Per-request access log for the editor server: one JSON line per request in data/logs/access.jsonl (log_dir),
with the client IP, path without query string, status and user agent. No bodies, cookies, authorization headers,
tokens or query strings. Refusals are logged. A logging failure never breaks a request."""
import json
import threading
from datetime import datetime

import doradeck_edit as ed
from test_doradeck_edit import FIXTURE, SETTINGS, FakeTransport, call

FAKE = "FAKETOKEN123"


def read_lines(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def start(tmp_path):
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, str(FIXTURE), transport=FakeTransport(False),
                         snapshot_dir=tmp_path, log_dir=tmp_path)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


def test_get_logged_without_query_or_secrets(tmp_path):
    s = start(tmp_path)
    try:
        status, _, _ = call(s, "GET", f"/api/state?token={FAKE}", None, {
            "User-Agent": "pytest-ua", "Authorization": "Bearer " + FAKE, "Cookie": "sid=" + FAKE})
    finally:
        s.shutdown()
        s.server_close()
    lines = read_lines(tmp_path / "access.jsonl")
    rec = lines[-1]
    assert rec["method"] == "GET"
    assert rec["path"] == "/api/state"
    assert rec["status"] == status
    assert rec["ip"] == "127.0.0.1"
    assert rec["user_agent"] == "pytest-ua"
    assert datetime.fromisoformat(rec["time"]).utcoffset() is not None
    raw = (tmp_path / "access.jsonl").read_text(encoding="utf-8")
    assert FAKE not in raw and "Bearer" not in raw and "sid=" not in raw


def test_refused_post_is_logged(tmp_path):
    s = start(tmp_path)
    try:
        status, _, _ = call(s, "POST", f"/api/room-edit?token={FAKE}", {"room": "x", "token": FAKE}, {"Origin": "http://evil.example"})
    finally:
        s.shutdown()
        s.server_close()
    assert status >= 400
    rec = read_lines(tmp_path / "access.jsonl")[-1]
    assert rec["method"] == "POST"
    assert rec["path"] == "/api/room-edit"
    assert rec["status"] == status
    assert FAKE not in (tmp_path / "access.jsonl").read_text(encoding="utf-8")


def test_client_ip_is_forwarded_client_only_from_loopback_peer():
    from access_log import client_ip
    assert client_ip("127.0.0.1", "198.51.100.1, 203.0.113.9") == "203.0.113.9"
    assert client_ip("198.51.100.4", "1.2.3.4") == "198.51.100.4"


def test_rotation_keeps_three_backups(tmp_path):
    from access_log import write
    path = str(tmp_path / "access.jsonl")
    rec = {"time": "t", "ip": "x", "method": "GET", "path": "/", "status": 200, "user_agent": "u" * 80}
    for _ in range(12):
        write(path, rec, cap=200, keep=3)
    assert (tmp_path / "access.jsonl.3").exists()
    assert not (tmp_path / "access.jsonl.4").exists()


def test_logging_failure_never_breaks_request(tmp_path, monkeypatch):
    import access_log
    s = start(tmp_path)

    def boom(*a, **kw):
        raise OSError("disk gone")

    monkeypatch.setattr(access_log, "write", boom)
    try:
        status, _, _ = call(s, "GET", "/api/state")
    finally:
        s.shutdown()
        s.server_close()
    assert status == 200
