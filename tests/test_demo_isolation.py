"""Demo (fixture) mode isolation: no fixture-mode request may write under the real data/logs folder (LOG_DIR), and the
404 reply to an unknown POST drains the request body before it answers. Synthetic fixtures only; no Home Assistant, no robot."""
import importlib.util
import json
import threading
from pathlib import Path

import dreame_sched as ds
import doradeck_edit as ed
from test_doradeck_edit import FIXTURE, SETTINGS, call

SENTINEL = "SENTINEL-REAL"
SENTINEL_PLAN = json.dumps({"base_rooms": [SENTINEL], "week_extras": {"Mon": [SENTINEL]}, "settings": {SENTINEL: [2, 1]}})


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


def _fresh_import():
    """Execute dreame_sched.py as a new module, so the import-time work is observable without touching the live one."""
    spec = importlib.util.spec_from_file_location("dreame_sched_fresh", Path(ds.__file__))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_importing_dreame_sched_reads_no_plan_file(monkeypatch):
    reads = []
    real_read = Path.read_text

    def spy(self, *a, **k):  # the owner plan answers with SENTINEL text, so a read can never touch the real file
        if self.name == "plan.json":
            reads.append(str(self))
            return SENTINEL_PLAN
        return real_read(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", spy)
    _fresh_import()
    assert reads == [], f"importing dreame_sched read the owner plan: {reads}"


def test_owner_plan_is_read_on_first_use_not_at_import(tmp_path):
    plan = tmp_path / "plan.json"  # control: the lazy read really happens, and really reads the file it is pointed at
    plan.write_text(SENTINEL_PLAN, encoding="utf-8")
    mod = _fresh_import()
    mod.PLAN_FILE = plan
    assert mod.BASE_ROOMS == [SENTINEL]
    assert mod.WEEK_EXTRAS["Mon"] == [SENTINEL]
    assert mod.PLAN_SETTINGS == {SENTINEL: (2, 1)}


def test_fixture_mode_never_shows_the_owner_plan(tmp_path, monkeypatch):
    plan = tmp_path / "plan.json"
    plan.write_text(SENTINEL_PLAN, encoding="utf-8")
    monkeypatch.setattr(ds, "PLAN_FILE", plan)
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, str(FIXTURE), snapshot_dir=tmp_path, log_dir=tmp_path,
                         loader=lambda: json.loads(FIXTURE.read_text("utf-8")))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        status, _, body = call(srv, "GET", "/api/plan")
    finally:
        srv.shutdown()
        srv.server_close()
    assert status == 200
    assert SENTINEL not in body


def test_unknown_path_post_drains_the_body_before_its_404(tmp_path, monkeypatch):
    from test_doradeck_edit import csrf_of
    drained = []
    real_drain = ed.EditHandler._drain_body

    def spy(self):  # every refusal drains the body first; the 404 must too, or Windows resets the socket before the reply
        drained.append(self.path)
        return real_drain(self)
    monkeypatch.setattr(ed.EditHandler, "_drain_body", spy)
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, str(FIXTURE), snapshot_dir=tmp_path, log_dir=tmp_path,
                         loader=lambda: json.loads(FIXTURE.read_text("utf-8")))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        tok = csrf_of(srv)
        for _ in range(25):  # looped: one unlucky socket reset is not a pass
            status, _, body = call(srv, "POST", "/api/no-such-route", {"pad": "x" * 4000}, {"X-CSRF": tok})
            assert status == 404, body
    finally:
        srv.shutdown()
        srv.server_close()
    assert drained == ["/api/no-such-route"] * 25
