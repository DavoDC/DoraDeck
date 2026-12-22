"""Regression tests for two handler defects: an idle connection that times out before any request line must not
raise AttributeError in log_message (self.command is unset), and a refused POST with a body larger than the old
drain bound must still be read in full so the client gets the 403 instead of a reset socket.
Fixtures are the ones in test_handler_hardening.py and test_doradeck_edit.py."""
import http.client
import json
import socket
import time

import doradeck_edit as ed
from test_handler_hardening import start_custom
from test_doradeck_edit import CAMERA


def test_an_idle_connection_that_times_out_logs_no_traceback(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ed.EditHandler, "timeout", 0.5)  # the real timeout is 30 s
    s = start_custom(tmp_path, CAMERA)
    try:
        port = s.server_address[1]
        idle = socket.create_connection(("127.0.0.1", port))  # connect, send no request line
        try:
            time.sleep(1.5)  # the server's read times out at 0.5 s and the handler logs it
        finally:
            idle.close()
        time.sleep(0.2)
        err = capsys.readouterr().err
        assert "Traceback" not in err, err
        assert "AttributeError" not in err, err
    finally:
        s.shutdown()
        s.server_close()


def test_the_drain_bound_covers_a_200000_byte_refused_body():
    # The old bound (64 KB + 4 KB) left about 130 KB unread, which can reset the socket on Windows before the 403.
    assert ed.DRAIN_LIMIT >= 200000
    assert ed.DRAIN_TIMEOUT == 2.0  # still one overall deadline, so a slow client cannot hold the thread


def test_a_refused_post_with_a_200000_byte_body_gets_its_403(tmp_path):
    s = start_custom(tmp_path, CAMERA)
    try:
        port = s.server_address[1]
        body = b"x" * 200000  # no X-CSRF header, so the POST is refused after its body is drained
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request("POST", "/api/preview", body=body,
                         headers={"Host": f"localhost:{port}", "Content-Type": "application/json"})
            resp = conn.getresponse()
            out = resp.read().decode("utf-8")
        finally:
            conn.close()
        assert resp.status == 403, out
        answer = json.loads(out)
        assert answer["ok"] is False and answer["refused"] == "csrf"
    finally:
        s.shutdown()
        s.server_close()
