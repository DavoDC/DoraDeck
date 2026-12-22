"""Behaviour tests for small functions that had no direct test. Each test calls the function and asserts its result.

Offline only: fake clocks, fake posts, tmp_path folders. Nothing reads the real config, cache or logs.
"""
import json
import os
from datetime import datetime
from types import SimpleNamespace

import pytest

import doradeck_edit
import dreame_write as dw
import edit_core as ec
import probe


# 1. doradeck_edit.failure_remembered: a failure replays for MAPS_FAIL_TTL, a success is never cached.

def test_failure_replays_for_ttl_then_source_is_asked_again(monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(doradeck_edit, "time", SimpleNamespace(monotonic=lambda: clock["t"]))
    calls = []

    def source(key=None):
        calls.append(key)
        if len(calls) == 1:
            raise OSError("home assistant down")
        return "map"

    get = doradeck_edit.failure_remembered(source)
    with pytest.raises(OSError):
        get()
    clock["t"] += doradeck_edit.MAPS_FAIL_TTL - 0.1
    with pytest.raises(OSError, match="home assistant down"):
        get()
    assert len(calls) == 1, "the failure must replay without calling the source"
    clock["t"] += 0.2  # now past the TTL
    assert get() == "map"
    assert len(calls) == 2


def test_success_is_not_cached(monkeypatch):
    monkeypatch.setattr(doradeck_edit, "time", SimpleNamespace(monotonic=lambda: 1000.0))
    calls = []

    def source(key=None):
        calls.append(key)
        return "map"

    get = doradeck_edit.failure_remembered(source)
    assert get() == "map"
    assert get() == "map"
    assert len(calls) == 2


# 2. doradeck_edit.save_names: identical content is not rewritten; changed content is.

def test_save_names_rewrites_only_when_content_changes(tmp_path, monkeypatch):
    writes = []
    real_put = doradeck_edit._cache_put

    def counting_put(folder, name, data):
        writes.append(name)
        real_put(folder, name, data)

    monkeypatch.setattr(doradeck_edit, "_cache_put", counting_put)
    store = {"floors": {"Zone M": {"3": "Zone N E"}}, "map_ids": {"13": "Zone M"}}

    doradeck_edit.save_names(tmp_path, store)
    doradeck_edit.save_names(tmp_path, json.loads(json.dumps(store)))  # same content, new object
    assert writes == [doradeck_edit.NAMES_FILE]

    changed = {"floors": {"Zone M": {"3": "Zone L"}}, "map_ids": {"13": "Zone M"}}
    doradeck_edit.save_names(tmp_path, changed)
    assert writes == [doradeck_edit.NAMES_FILE, doradeck_edit.NAMES_FILE]
    assert json.loads((tmp_path / doradeck_edit.NAMES_FILE).read_text(encoding="utf-8")) == changed


# 3. doradeck_edit.saved_state: garbage and incomplete files give None; a complete file gives (state, saved_at).

def test_saved_state_rejects_non_json_and_incomplete_files(tmp_path):
    (tmp_path / "state.json").write_bytes(b"\x00\xff not json {")
    assert doradeck_edit.saved_state(tmp_path) is None

    (tmp_path / "state.json").write_text(json.dumps({"state": {}}), encoding="utf-8")
    assert doradeck_edit.saved_state(tmp_path) is None


def test_saved_state_returns_state_and_saved_at_for_complete_file(tmp_path):
    (tmp_path / "state.json").write_text(
        json.dumps({"state": {"battery": 80}, "saved_at": "2026-12-10T10:00:00"}), encoding="utf-8")
    assert doradeck_edit.saved_state(tmp_path) == ({"battery": 80}, "2026-12-10T10:00:00")


# 4. doradeck_edit.is_png: signature bytes only.

def test_is_png_true_for_png_signature_bytes():
    assert doradeck_edit.is_png(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16) is True


def test_is_png_false_for_gif_bytes_and_for_str():
    assert doradeck_edit.is_png(b"GIF89a" + b"\x00" * 16) is False
    assert doradeck_edit.is_png("\x89PNG\r\n\x1a\n") is False


# 5 and 6. dreame_write.select_map: bad ids are refused before any post; a failed post says the floor did not switch.

SETTINGS = {"entity": "vacuum.dora", "url": "http://ha.invalid", "token": "t"}


@pytest.mark.parametrize("bad_id", [True, 0, "13"])
def test_select_map_refuses_bad_map_id_before_posting(bad_id):
    posts = []

    def post(path, payload):
        posts.append((path, payload))
        return 200

    with pytest.raises(dw.WriteRefused):
        dw.select_map(SETTINGS, bad_id, post=post)
    assert posts == []


def test_select_map_happy_path_posts_the_map_id():
    posts = []

    def post(path, payload):
        posts.append((path, payload))
        return 200

    result = dw.select_map(SETTINGS, 13, post=post)
    assert posts == [(dw.SELECT_MAP_SERVICE, {"entity_id": "vacuum.dora", "map_id": 13})]
    assert result == {"sent": True, "status": 200, "body": {"entity_id": "vacuum.dora", "map_id": 13}}


def test_select_map_post_failure_says_floor_not_switched():
    def post(path, payload):
        raise OSError("connection reset")

    with pytest.raises(dw.WriteRefused) as info:
        dw.select_map(SETTINGS, 13, post=post)
    assert "did not switch floors" in str(info.value)
    assert info.value.detail.startswith("floor switch failed: OSError")


# 7. edit_core.learn_attrs: named rooms are learned per floor, nameless rooms skipped, map id recorded.

def test_learn_attrs_learns_named_rooms_and_selected_map_id():
    store = ec.learn_attrs(ec.empty_store(), {
        "rooms": {"Zone M": [{"id": 3, "name": "Zone N E"}, {"name": "x"}]},
        "selected_map": "Zone M",
        "selected_map_id": 13,
    })
    assert store["floors"]["Zone M"] == {"3": "Zone N E"}
    assert store["map_ids"]["13"] == "Zone M"


# 8. probe.cache_is_fresh: fresh only for 0 to CACHE_WINDOW_S seconds before now.

NOW = datetime(2026, 12, 10, 12, 0, 0)


def _cache_file_at(tmp_path, seconds_from_now):
    path = tmp_path / probe.STATE_CACHE
    path.write_text("{}", encoding="utf-8")
    t = NOW.timestamp() + seconds_from_now
    os.utime(path, (t, t))
    return tmp_path


def test_cache_is_fresh_within_window(tmp_path):
    assert probe.cache_is_fresh(_cache_file_at(tmp_path, -10), NOW) is True


def test_cache_is_not_fresh_past_window(tmp_path):
    # Real window is probe.CACHE_WINDOW_S (30 s), so a file 100 s old is stale. The brief expected True here.
    assert probe.CACHE_WINDOW_S == 30
    assert probe.cache_is_fresh(_cache_file_at(tmp_path, -100), NOW) is False


def test_cache_is_not_fresh_when_mtime_is_in_the_future(tmp_path):
    assert probe.cache_is_fresh(_cache_file_at(tmp_path, 10), NOW) is False


def test_cache_is_not_fresh_when_file_missing(tmp_path):
    assert probe.cache_is_fresh(tmp_path, NOW) is False


# 9. probe.mask_value and doradeck_edit.png_size: one happy and one malformed input each.

def test_mask_value_hides_network_keys_and_ipv4_strings():
    masked = probe.mask_value({"ssid": "home", "rooms": ["Zone M"], "nested": {"ip": "192.0.2.5"}})
    assert masked == {"ssid": probe.HIDDEN, "rooms": ["Zone M"], "nested": {"ip": probe.HIDDEN}}


def test_mask_value_passes_non_string_leaves_and_hides_ip_in_text():
    assert probe.mask_value(None) is None
    assert probe.mask_value(42) == 42
    assert probe.mask_value({"note": "reach 192.0.2.6 now"}) == {"note": probe.HIDDEN}


def _png_header(width, height):
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + width.to_bytes(4, "big") + height.to_bytes(4, "big")


def test_png_size_reads_width_and_height_from_ihdr():
    assert doradeck_edit.png_size(_png_header(640, 480)) == (640, 480)


def test_png_size_is_zero_for_non_png_and_truncated_input():
    assert doradeck_edit.png_size(b"GIF89a" + b"\x00" * 30) == (0, 0)
    assert doradeck_edit.png_size(b"\x89PNG\r\n\x1a\n\x00\x00") == (0, 0)
