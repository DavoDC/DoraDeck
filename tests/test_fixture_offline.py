"""--fixture (offline saved data) must never reach the robot or Home Assistant, even on a preview.

The preview calls transport.read() when the transport is enabled. make_server() used to default to
dw.ContainerTransport() (ENABLED = True) in fixture mode, so a fixture preview could still run docker.
"""
import json
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import doradeck_edit as ed
import dreame_sched as ds
import dreame_write as dw

FIXTURE = Path(__file__).parent / "fixtures" / "ha_state_sample.json"
SETTINGS = {"url": "http://127.0.0.1:1", "token": "test-token-XYZ-123", "entity": "vacuum.dora_l40"}
DRAFT = {"adds": [{"days": ["Mon"], "time": "13:00", "rooms": [2, 11]}], "edits": [], "deletes": []}


@pytest.fixture
def live_calls(monkeypatch):
    """Count every route to the robot or Home Assistant: ds.ha_get, ContainerTransport.read and docker (_run)."""
    calls = []

    def counted_get(path, settings):
        calls.append(("ha_get", path))
        raise OSError("counted: no Home Assistant in fixture mode")

    real_read = dw.ContainerTransport.read

    def counted_read(self):
        calls.append(("read", None))
        return real_read(self)

    def counted_run(self, mode, value=None):
        calls.append(("docker", mode))
        raise OSError("counted: no docker in fixture mode")

    monkeypatch.setattr(ds, "ha_get", counted_get)
    monkeypatch.setattr(dw.ContainerTransport, "read", counted_read)
    monkeypatch.setattr(dw.ContainerTransport, "_run", counted_run)
    return calls


def call_post(srv, path, body, csrf):
    port = srv.server_address[1]
    # 127.0.0.1, not localhost: on Windows "localhost" tries ::1 first and waits ~2s before falling back to IPv4.
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Host": f"localhost:{port}", "Content-Type": "application/json", "X-CSRF": csrf})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def csrf_of(srv):
    port = srv.server_address[1]
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as r:
        return re.search(r'name="csrf" content="([^"]+)"', r.read().decode("utf-8")).group(1)


def test_fixture_mode_builds_a_transport_that_is_not_enabled(tmp_path):
    """The default transport in fixture mode is off, so the robot read is skipped outright."""
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, str(FIXTURE), cache_dir=None, snapshot_dir=tmp_path, log_dir=tmp_path)
    try:
        assert srv.RequestHandlerClass.transport.ENABLED is False
    finally:
        srv.server_close()


def test_a_fixture_preview_makes_zero_live_calls(tmp_path, live_calls):
    """Starts the server the way main() does for --fixture (no transport argument) and previews a draft."""
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, str(FIXTURE), cache_dir=None, snapshot_dir=tmp_path, log_dir=tmp_path)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        status, out = call_post(srv, "/api/preview", DRAFT, csrf_of(srv))
        assert status == 200 and json.loads(out).get("plan_id")
        assert live_calls == []
    finally:
        srv.shutdown()
        srv.server_close()
