"""/api/map must not redo work on identical input: one planner pass, no file rewrites, one state.json read per request."""
import json
import threading
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import doradeck_edit as ed

FIXTURE = Path(__file__).parent / "fixtures" / "ha_state_sample.json"
SETTINGS = {"url": "http://127.0.0.1:1", "token": "test-token-XYZ-123", "entity": "vacuum.dora_l40"}
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + (900).to_bytes(4, "big") + (700).to_bytes(4, "big") + b"rest"
CAMERA = {"calibration_points": [{"vacuum": {"x": 0, "y": 0}, "map": {"x": 454, "y": 898}},
                                 {"vacuum": {"x": 1000, "y": 0}, "map": {"x": 454, "y": 978}},
                                 {"vacuum": {"x": 0, "y": 1000}, "map": {"x": 534, "y": 898}}],
          "rooms": {"2": {"room_id": 2, "name": "Zone A", "x0": -700, "y0": 3650, "x1": 2700, "y1": 6500}}}


class FakeTransport:
    ENABLED = False

    def send(self, value):
        raise AssertionError("a map read must never send")

    def read(self):
        raise RuntimeError("robot read unavailable")


def call(s, path):
    port = s.server_address[1]
    req = urllib.request.Request(f"http://localhost:{port}{path}", headers={"Host": f"localhost:{port}"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, r.read()


def test_identical_api_map_requests_do_no_repeat_work(tmp_path, monkeypatch):
    analyse_calls = []
    real_analyse = ed.planner.analyse

    def counting_analyse(*a, **k):
        # stands in for the measured map (the fake PNG cannot be measured); the count is what matters here
        analyse_calls.append(1)
        return {"areas": {}, "room_minutes": {}, "base": {}, "days": []}

    state_reads = []
    real_get = ed._cache_get

    def counting_get(folder, name):
        if name == "state.json":
            state_reads.append(1)
        return real_get(folder, name)

    writes = []
    real_put = ed._cache_put

    def counting_put(folder, name, data):
        writes.append(name)
        return real_put(folder, name, data)

    monkeypatch.setattr(ed.planner, "analyse", counting_analyse)
    monkeypatch.setattr(ed, "_cache_get", counting_get)
    monkeypatch.setattr(ed, "_cache_put", counting_put)

    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=FakeTransport(), snapshot_dir=tmp_path,
                         loader=lambda: json.loads(FIXTURE.read_text("utf-8")), log_dir=tmp_path,
                         map_source=lambda: (CAMERA, PNG),
                         maps_source=lambda: [{"key": "current", "name": "MapA", "active": True}],
                         saved_source=None, cache_dir=tmp_path / "cache")
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        assert call(srv, "/api/map")[0] == 200  # request one: the first pass, writes allowed
        first_writes, first_reads = len(writes), len(state_reads)
        writes.clear()
        state_reads.clear()
        assert call(srv, "/api/map")[0] == 200  # request two: identical input, must reuse everything

        problems = []
        if len(analyse_calls) != 1:
            problems.append(f"planner.analyse ran {len(analyse_calls)} times for 2 identical requests (want 1)")
        if writes:
            problems.append(f"cache files rewritten on request two: {writes} (request one wrote {first_writes})")
        if len(state_reads) != 1:
            problems.append(f"state.json read {len(state_reads)} times on request two (want 1)")
        if first_reads != 1:
            problems.append(f"state.json read {first_reads} times on request one (want 1)")
        assert not problems, "\n".join(problems)
    finally:
        srv.shutdown()
        srv.server_close()


def _floor_with_saved_at(tmp_path, age_minutes):
    """Save the Loft floor once, then age its saved_at to `age_minutes` ago; the camera and picture are unchanged."""
    cache = tmp_path / "cache"
    fake = SimpleNamespace(cache_dir=cache, fixture=False,
                           _maps_list=lambda: [{"key": "k1", "name": "Loft", "active": False}])
    ed.EditHandler._floor_memory(fake, "k1", CAMERA, PNG, None)
    meta = cache / "floor-loft.json"
    d = json.loads(meta.read_bytes())
    d["saved_at"] = (datetime.now() - timedelta(minutes=age_minutes)).isoformat(timespec="seconds")
    meta.write_bytes(json.dumps(d).encode("utf-8"))
    ed.EditHandler._floor_memory(fake, "k1", CAMERA, PNG, None)  # same content: rewritten only if the stamp is old
    return json.loads(meta.read_bytes())["saved_at"]


def test_unchanged_floor_is_rewritten_when_its_last_seen_is_over_ten_minutes_old(tmp_path):
    stamp = datetime.fromisoformat(_floor_with_saved_at(tmp_path, 11))
    assert datetime.now() - stamp < timedelta(minutes=1), "11-minute-old saved_at was not refreshed"


def test_unchanged_floor_is_not_rewritten_while_its_last_seen_is_recent(tmp_path):
    stamp = datetime.fromisoformat(_floor_with_saved_at(tmp_path, 1))
    assert datetime.now() - stamp >= timedelta(minutes=0.9), "1-minute-old saved_at was rewritten"
