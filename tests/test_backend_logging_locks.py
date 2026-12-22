"""Backend locks and logging: the crop and erase caches are safe under threads, and silent read failures name their exception type on stderr."""
import threading
import time
from types import SimpleNamespace

import doradeck_edit as ed


def test_crop_and_erase_caches_are_safe_under_eight_threads(monkeypatch):
    # Eight threads, differing keys, a slow fake so any unguarded check-then-set overlaps. Expect no exception and
    # every result equal to what the fake returns for that input. Simultaneous misses may compute twice (no per-key lock).
    def slow(tag):
        def fake(png, layout, *rest):
            time.sleep(0.002)
            return (tag, png, layout["i"]) if isinstance(layout, dict) else (tag, png)
        return fake

    monkeypatch.setattr(ed.ec, "crop_map", slow("crop"))
    monkeypatch.setattr(ed.ec, "erase_discs", slow("erase"))
    monkeypatch.setattr(ed.ec, "map_icon_discs", lambda layout: [(1, 2, 3)])
    errors = []

    def worker(n):
        try:
            for i in range(60):
                k = (n * 7 + i) % 9
                png = bytes([k]) * 4
                layout = {"i": k}
                got = ed.crop_cached(png, layout)
                assert got == ("crop", png, k), got
                got = ed.erase_cached(png, layout)
                assert got == ("erase", png), got
        except Exception as e:  # collected so the test reports the first failure
            errors.append(repr(e))

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors, errors[:3]


def test_cache_hit_for_one_key_does_not_wait_for_a_slow_compute_of_another(monkeypatch):
    # Key A's compute blocks until released. A hit for key B (primed first) must return while A is still computing.
    release = threading.Event()

    def fake(png, layout, *rest):
        if layout.get("slow"):
            release.wait(5)
        return ("crop", png)

    monkeypatch.setattr(ed.ec, "crop_map", fake)
    ed.crop_cached(b"B", {"slow": False})  # prime key B
    slow_t = threading.Thread(target=ed.crop_cached, args=(b"A", {"slow": True}))
    slow_t.start()
    try:
        hit = {}
        hit_t = threading.Thread(target=lambda: hit.update(got=ed.crop_cached(b"B", {"slow": False})))
        hit_t.start()
        hit_t.join(1)
        assert not hit_t.is_alive(), "a cache hit waited behind an unrelated slow compute"
        assert hit["got"] == ("crop", b"B")
    finally:
        release.set()
        slow_t.join(5)


def test_live_table_state_list_failure_logs_exception_type_only(monkeypatch, capsys):
    monkeypatch.setattr(ed, "_last_logged", {})
    def boom(path, settings):
        raise RuntimeError("secret-token-in-url")
    monkeypatch.setattr(ed.ds, "ha_get", boom)
    h = SimpleNamespace(settings={"entity": "vacuum.x"})
    assert ed.EditHandler._live_table(h, {"rooms": {}}) == {}
    err = capsys.readouterr().err
    assert "RuntimeError" in err and "_live_table" in err
    assert "secret-token-in-url" not in err


def test_ha_outage_lines_are_throttled_to_one_per_message_per_minute(monkeypatch, capsys):
    clock = {"t": 1000.0}
    monkeypatch.setattr(ed, "_last_logged", {})
    monkeypatch.setattr(ed, "_log_clock", lambda: clock["t"])
    def boom(path, settings):
        raise ConnectionError("down")
    monkeypatch.setattr(ed.ds, "ha_get", boom)
    h = SimpleNamespace(settings={"entity": "vacuum.x"}, _saved_rooms=lambda: {"1": {"name": "Zone N E"}})
    lines = lambda: [ln for ln in capsys.readouterr().err.splitlines() if "_live_" in ln]
    for t in (1000.0, 1030.0):
        clock["t"] = t
        ed.EditHandler._live_table(h, {"rooms": {}})
        ed.EditHandler._live_fill(h, "Zone N E", (None, None))
    assert len(lines()) == 2, "one _live_table line and one _live_fill line in the first minute"
    clock["t"] = 1061.0
    ed.EditHandler._live_table(h, {"rooms": {}})
    assert len(lines()) == 1, "the next line is allowed once 60 s have passed"


def test_live_fill_per_entity_read_failure_logs_exception_type_only(monkeypatch, capsys):
    monkeypatch.setattr(ed, "_last_logged", {})  # the throttle is process-wide: start from an empty one
    def boom(path, settings):
        raise ConnectionError("https://secret.example/token")
    monkeypatch.setattr(ed.ds, "ha_get", boom)
    h = SimpleNamespace(settings={"entity": "vacuum.x"}, _saved_rooms=lambda: {"1": {"name": "Zone N E"}})
    got = ed.EditHandler._live_fill(h, "Zone N E", (None, None))
    assert got == (None, None)
    err = capsys.readouterr().err
    assert "ConnectionError" in err
    assert "secret.example" not in err


def test_load_names_bad_cache_json_logs_exception_type_only(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(ed, "_cache_get", lambda folder, name: b"{not json")
    store = ed.load_names(str(tmp_path))
    assert store is not None
    err = capsys.readouterr().err
    assert "load_names" in err and "JSONDecodeError" in err
