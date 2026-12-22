"""Fixture mode (--fixture) must load no real config: every served or written byte comes from fixtures or the tracked examples.

The owner's real files (config.json, planner.json, plan.json, tailnet.json) are pointed at a temp dir that holds
SENTINEL values. Fixture mode must never serve them, must never write under the real config/ or data/ folders,
and must not read them at startup. Offline: the editor is served on an ephemeral loopback port, no network.
"""
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import dreame_sched as ds
import doradeck_edit as ed
import planner
import tailnet_guard as tg

REPO = Path(__file__).resolve().parent.parent
FIXTURE = Path(__file__).parent / "fixtures" / "ha_state_sample.json"
SENTINEL = "SENTINEL-REAL"
SETTINGS = {"url": "http://127.0.0.1:1", "token": "test-token-XYZ-123", "entity": "vacuum.dora_l40"}
GETS = ["/api/state", "/api/plan", "/api/maps", "/api/live", "/api/history", "/api/activity", "/api/build", "/api/map.png"]


@pytest.fixture
def real_config(tmp_path, monkeypatch):
    """Every real config path the editor could read, redirected to a temp dir full of SENTINEL values."""
    real = tmp_path / "real"
    real.mkdir()
    (real / "config.json").write_text(json.dumps({
        "ha_url": "http://127.0.0.1:1", "ha_token": "SENTINEL-TOKEN", "entity_id": "vacuum.sentinel_real",
        "ha_device_id": "SENTINEL-DEVICE",
        "reminders": [{"text": SENTINEL, "days": ["Mon"], "time": "13:00"}]}), "utf-8")
    (real / "planner.json").write_text(json.dumps({
        "min_per_m2": 2.0, "overhead_min": {}, "min_per_m2_by_room": {}, "daily_base": [SENTINEL],
        "cleans_per_week": {SENTINEL: 2}, "pinned_days": {}, "forbidden_days": {}, "skip_rooms": [],
        "day_cap_min": 60, "double_gaps": [3, 4], "room_settings": {SENTINEL: [2, 1]}}), "utf-8")
    (real / "plan.json").write_text(json.dumps({
        "base_rooms": [SENTINEL], "week_extras": {"Mon": [SENTINEL]}, "settings": {SENTINEL: [2, 1]}}), "utf-8")
    (real / "tailnet.json").write_text(json.dumps({"allowed_logins": [SENTINEL.lower() + "@example.invalid"]}), "utf-8")
    monkeypatch.setattr(ds, "CONFIG_PATH", real / "config.json")
    monkeypatch.setattr(ed, "REMINDERS_CONFIG", real / "config.json")
    monkeypatch.setattr(planner, "PLANNER_FILE", real / "planner.json")
    monkeypatch.setattr(tg, "CONFIG_FILE", real / "tailnet.json")
    monkeypatch.setattr(ds, "PLAN_FILE", real / "plan.json")
    # the plan file is read once at import (dreame_sched); simulate that import having seen the real plan
    monkeypatch.setattr(ds, "BASE_ROOMS", [SENTINEL])
    monkeypatch.setattr(ds, "WEEK_EXTRAS", {d: ([SENTINEL] if d == "Mon" else []) for d in ds.DAY_NAMES})
    monkeypatch.setattr(ds, "PLAN_SETTINGS", {SENTINEL: (2, 1)})
    return real


def _tree(root):
    """(relative path, mtime, size) of every file under root; [] when root is absent."""
    if not root.exists():
        return []
    return sorted((str(p.relative_to(root)), p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*") if p.is_file())


def _serve(settings, out):
    srv = ed.make_server("127.0.0.1", 0, settings, str(FIXTURE), snapshot_dir=out, log_dir=out,
                         loader=lambda: json.loads(FIXTURE.read_text("utf-8")))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


def _get(port, path):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_fixture_serves_and_writes_no_real_config(real_config, tmp_path):
    out = tmp_path / "out"  # the only folder the editor may write to in this test
    out.mkdir()
    before = {d: _tree(REPO / d) for d in ("config", "data")}
    srv = _serve(SETTINGS, out)
    try:
        served = {path: _get(srv.server_address[1], path) for path in GETS}
    finally:
        srv.shutdown()
        srv.server_close()
    assert served["/api/state"][0] == 200  # the sweep really reached the editor, so the checks below mean something
    for path, (_status, body) in served.items():
        assert SENTINEL.encode() not in body, f"{path} served the real config"
    for f in out.rglob("*"):
        if f.is_file():
            assert SENTINEL.encode() not in f.read_bytes(), f"{f.name} written with the real config"
    after = {d: _tree(REPO / d) for d in ("config", "data")}
    assert after == before, "fixture mode wrote or changed a file under the real config/ or data/ folders"


def test_startup_settings_in_fixture_mode_read_no_real_config(real_config):
    fixture_settings = ed.startup_settings(True)
    text = json.dumps(fixture_settings)
    for secret in (SENTINEL, "SENTINEL-TOKEN", "SENTINEL-DEVICE", "sentinel_real"):
        assert secret not in text
    assert ed.startup_settings(False)["token"] == "SENTINEL-TOKEN"  # control: a live run still reads the real file
