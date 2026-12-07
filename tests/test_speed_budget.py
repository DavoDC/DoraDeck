"""Speed budgets with fakes: HA GETs per /api/map, the crop cache, per-route timing, the cached robot read."""
import json

import doradeck_edit as ed
from test_doradeck_edit import CAMERA, DRAFT, PNG, FakeTransport, call, csrf_of, start, start_with_map

ROOMS = {str(i): {"room_id": i, "name": f"Room{i}", "x0": 0, "y0": 0, "x1": 100, "y1": 100} for i in range(1, 9)}
CAM8 = dict(CAMERA, rooms=ROOMS)


def _states():
    out = [{"entity_id": "vacuum.dora_l40", "state": "docked", "attributes": {}}]
    for i in ROOMS:
        out.append({"entity_id": f"select.dora_l40_room_{i}_suction_level", "state": "turbo"})
        out.append({"entity_id": f"select.dora_l40_room_{i}_cleaning_times", "state": "2x"})
    return out


def test_api_map_makes_a_constant_number_of_ha_gets_not_two_per_room(tmp_path, monkeypatch):
    paths = []
    monkeypatch.setattr(ed.ds, "ha_get", lambda path, settings: paths.append(path) or _states())
    s = start_with_map(tmp_path, lambda: (CAM8, PNG))
    try:
        assert call(s, "GET", "/api/map")[0] == 200
        assert not any(p.startswith("/api/states/select.") for p in paths)
        assert len(paths) <= 2, paths  # floor list + one /api/states read for the whole table
    finally:
        s.shutdown()
        s.server_close()


def test_live_table_values_come_from_the_single_states_read(monkeypatch):
    monkeypatch.setattr(ed.ds, "ha_get", lambda path, settings: _states())
    h = type("H", (), {"settings": {"entity": "vacuum.dora_l40"}})()
    got = ed.EditHandler._live_table(h, CAM8)
    assert got["Room3"] == (3, 2) and len(got) == 8


def test_crop_runs_once_for_the_same_image_and_layout(monkeypatch):
    calls = []
    monkeypatch.setattr(ed.ec, "crop_map", lambda png, layout: calls.append(1) or (png, layout))
    ed._crop_cache.clear()
    a = ed.crop_cached(PNG, {"x": 1})
    b = ed.crop_cached(PNG, {"x": 1})
    assert a == b and len(calls) == 1
    ed.crop_cached(PNG + b"x", {"x": 1})
    assert len(calls) == 2


def test_each_route_logs_a_took_time(tmp_path, capsys):
    s = start_with_map(tmp_path, lambda: (CAMERA, PNG))
    try:
        call(s, "GET", "/api/build")
        assert "took" in capsys.readouterr().err
    finally:
        s.shutdown()
        s.server_close()


class Counting(FakeTransport):
    reads = 0

    def read(self):
        Counting.reads += 1
        return super().read()


def _run(tmp_path, monkeypatch, ttl):
    monkeypatch.setattr(ed, "READ_TTL", ttl)
    Counting.reads = 0
    t = Counting(True)
    t.live = "7-1-06:00-1111111-1-1-0-0-0"
    return t, start(tmp_path, transport=t)


def test_preview_then_apply_reads_the_robot_once(tmp_path, monkeypatch):
    t, s = _run(tmp_path, monkeypatch, 20)
    try:
        tok = csrf_of(s)
        pv = json.loads(call(s, "POST", "/api/preview", DRAFT, {"X-CSRF": tok})[2])
        json.loads(call(s, "POST", "/api/preview", DRAFT, {"X-CSRF": tok})[2])
        assert Counting.reads == 1  # two previews, one robot read
        status, _, out = call(s, "POST", "/api/apply", dict(DRAFT, confirm=True, plan_id=pv["plan_id"]), {"X-CSRF": tok})
        assert status == 200 and Counting.reads == 2  # apply reuses the cached list; the only new read is its own read-back
    finally:
        s.shutdown()
        s.server_close()


def test_the_cached_read_is_dropped_after_an_apply(tmp_path, monkeypatch):
    t, s = _run(tmp_path, monkeypatch, 20)
    try:
        tok = csrf_of(s)
        pv = json.loads(call(s, "POST", "/api/preview", DRAFT, {"X-CSRF": tok})[2])
        call(s, "POST", "/api/apply", dict(DRAFT, confirm=True, plan_id=pv["plan_id"]), {"X-CSRF": tok})
        before = Counting.reads
        call(s, "POST", "/api/preview", DRAFT, {"X-CSRF": tok})
        assert Counting.reads == before + 1
    finally:
        s.shutdown()
        s.server_close()


def test_a_zero_ttl_reads_every_time(tmp_path, monkeypatch):
    t, s = _run(tmp_path, monkeypatch, 0)
    try:
        tok = csrf_of(s)
        call(s, "POST", "/api/preview", DRAFT, {"X-CSRF": tok})
        call(s, "POST", "/api/preview", DRAFT, {"X-CSRF": tok})
        assert Counting.reads == 2
    finally:
        s.shutdown()
        s.server_close()


def test_a_fallback_read_is_not_cached(tmp_path, monkeypatch):
    class Fallback(Counting):
        last_read_source = "ha"
    monkeypatch.setattr(ed, "READ_TTL", 20)
    Counting.reads = 0
    t = Fallback(True)
    t.live = "7-1-06:00-1111111-1-1-0-0-0"
    s = start(tmp_path, transport=t)
    try:
        tok = csrf_of(s)
        call(s, "POST", "/api/preview", DRAFT, {"X-CSRF": tok})
        call(s, "POST", "/api/preview", DRAFT, {"X-CSRF": tok})
        assert Counting.reads == 2
    finally:
        s.shutdown()
        s.server_close()
