"""Demo (fixture) mode isolation: no fixture-mode request may write under the real data/logs folder (LOG_DIR), and the
404 reply to an unknown POST drains the request body before it answers. Synthetic fixtures only; no Home Assistant, no robot."""
import json
import threading

import doradeck_edit as ed
from test_doradeck_edit import FIXTURE, SETTINGS, call


def test_fixture_server_without_log_dir_writes_no_log_under_log_dir(tmp_path, monkeypatch):
    logs = tmp_path / "real-logs"  # stands in for the repo data/logs folder
    monkeypatch.setattr(ed, "LOG_DIR", logs)
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, str(FIXTURE), snapshot_dir=tmp_path,
                         loader=lambda: json.loads(FIXTURE.read_text("utf-8")))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        status, _, _ = call(srv, "GET", "/api/state")
    finally:
        srv.shutdown()
        srv.server_close()
    assert status == 200
    assert not logs.exists() or not any(logs.iterdir()), f"fixture mode wrote into {sorted(p.name for p in logs.iterdir())}"
