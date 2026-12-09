"""Backend locks and logging: the crop and erase caches are safe under threads, and silent read failures name their exception type on stderr."""
import threading
import time
from types import SimpleNamespace

import doradeck_edit as ed


def test_crop_and_erase_caches_are_safe_under_eight_threads(monkeypatch):
    # Eight threads, differing keys, a slow fake so any unguarded check-then-set overlaps. Expect no exception,
    # every result equal to what the fake returns for that input, and never two computes in flight at once.
    in_flight = {"now": 0, "max": 0}
    count_lock = threading.Lock()

    def slow(tag):
        def fake(png, layout, *rest):
            with count_lock:
                in_flight["now"] += 1
                in_flight["max"] = max(in_flight["max"], in_flight["now"])
            time.sleep(0.002)
            with count_lock:
                in_flight["now"] -= 1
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
    assert in_flight["max"] == 1, in_flight


def test_live_table_state_list_failure_logs_exception_type_only(monkeypatch, capsys):
    def boom(path, settings):
        raise RuntimeError("secret-token-in-url")
    monkeypatch.setattr(ed.ds, "ha_get", boom)
    h = SimpleNamespace(settings={"entity": "vacuum.x"})
    assert ed.EditHandler._live_table(h, {"rooms": {}}) == {}
    err = capsys.readouterr().err
    assert "RuntimeError" in err and "_live_table" in err
    assert "secret-token-in-url" not in err


def test_live_fill_per_entity_read_failure_logs_exception_type_only(monkeypatch, capsys):
    def boom(path, settings):
        raise ConnectionError("https://secret.example/token")
    monkeypatch.setattr(ed.ds, "ha_get", boom)
    h = SimpleNamespace(settings={"entity": "vacuum.x"}, _saved_rooms=lambda: {"1": {"name": "Kitchen"}})
    got = ed.EditHandler._live_fill(h, "Kitchen", (None, None))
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
