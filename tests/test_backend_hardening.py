"""Backend hardening: odd request bodies, odd cache JSON, and a racing plan confirm. Every test calls the helper directly."""
import json
import threading
import types
from types import SimpleNamespace

import doradeck_edit as ed


def test_draft_coerces_non_list_keys_to_empty_lists():
    # A body like {"adds": 5} must not raise TypeError from iterating an int or None.
    assert ed.EditHandler._draft(None, {"adds": 5}) == ([], [], [])
    assert ed.EditHandler._draft(None, {"edits": None}) == ([], [], [])
    assert ed.EditHandler._draft(None, {"deletes": "x"}) == ([], [], [])


def test_draft_keeps_valid_entries_next_to_a_bad_key():
    got = ed.EditHandler._draft(None, {"adds": [{"a": 1}, 3], "edits": 7, "deletes": [4, "z"]})
    assert got == ([{"a": 1}], [], [4])


def test_draft_dedupes_delete_ids():
    assert ed.EditHandler._draft(None, {"deletes": [5, 5, 7, 5]}) == ([], [], [5, 7])


def test_remembered_cache_that_is_not_a_dict_falls_through_to_the_miss_path(tmp_path):
    # A saved map.json that parses to a list or a number is a miss, not a TypeError.
    for raw in (b"[1]", b"5"):
        (tmp_path / "map.json").write_bytes(raw)
        (tmp_path / "map.png").write_bytes(b"png")
        get = ed.remembered(lambda: None, tmp_path)
        try:
            get()
        except OSError:
            continue  # the documented miss: no live map and none saved
        raise AssertionError(f"cache {raw!r} did not fall through to the miss path")


def test_floor_memory_cache_that_is_not_a_dict_falls_through(tmp_path):
    fake = SimpleNamespace(cache_dir=tmp_path, fixture=False,
                           _maps_list=lambda: [{"key": "k1", "name": "Zone B", "active": False}])
    (tmp_path / "floor-zone-b.json").write_bytes(b"[1]")
    (tmp_path / "floor-zone-b.png").write_bytes(b"png")
    cam = {"rooms": {}}
    got = ed.EditHandler._floor_memory(fake, "k1", cam, b"live", None)
    assert got == (cam, b"live", None)


def test_remembered_cache_with_non_dict_attrs_falls_through_to_the_miss_path(tmp_path):
    # attrs that is a list or a number is not a map: a miss, not a 5 handed back as the camera.
    for raw in (b'{"attrs": [1], "saved_at": 1}', b'{"attrs": 5, "saved_at": 1}'):
        (tmp_path / "map.json").write_bytes(raw)
        (tmp_path / "map.png").write_bytes(b"png")
        get = ed.remembered(lambda: None, tmp_path)
        try:
            get()
        except OSError:
            continue  # the documented miss: no live map and none saved
        raise AssertionError(f"cache {raw!r} was served as a map")


def test_floor_memory_with_non_dict_attrs_falls_through(tmp_path):
    fake = SimpleNamespace(cache_dir=tmp_path, fixture=False,
                           _maps_list=lambda: [{"key": "k1", "name": "Zone B", "active": False}])
    cam = {"rooms": {}}
    for raw in (b'{"attrs": [1], "saved_at": 1}', b'{"attrs": 5, "saved_at": 1}'):
        (tmp_path / "floor-zone-b.json").write_bytes(raw)
        (tmp_path / "floor-zone-b.png").write_bytes(b"png")
        got = ed.EditHandler._floor_memory(fake, "k1", cam, b"live", None)
        assert got == (cam, b"live", None), (raw, got)


def test_load_names_skips_a_floor_file_with_non_dict_attrs_and_keeps_reading(tmp_path, monkeypatch):
    learned = []
    monkeypatch.setattr(ed.ec, "learn_floor", lambda store, name, *rest: learned.append(name))
    (tmp_path / "floor-a.json").write_bytes(b'{"attrs": [1]}')  # attrs is not a dict: that file is skipped
    (tmp_path / "floor-b.json").write_bytes(json.dumps({"attrs": {"map_name": "Ground", "map_id": 3}}).encode())
    ed.load_names(tmp_path)
    assert learned == ["Ground"], f"the loop stopped at the bad file: {learned}"


def test_load_names_skips_a_non_dict_floor_file_and_keeps_reading(tmp_path, monkeypatch):
    learned = []
    monkeypatch.setattr(ed.ec, "learn_floor", lambda store, name, *rest: learned.append(name))
    (tmp_path / "floor-a.json").write_bytes(b"[1]")  # not a dict: skipped
    (tmp_path / "floor-b.json").write_bytes(json.dumps({"attrs": {"map_name": "Ground", "map_id": 3}}).encode())
    ed.load_names(tmp_path)
    assert learned == ["Ground"], f"the loop stopped at the bad file: {learned}"


class RacyPlans(list):
    """A plan list that holds both racers at the membership check, so each sees the plan before either removes it."""
    gate = None

    def __contains__(self, item):
        hit = list.__contains__(self, item)
        if RacyPlans.gate is not None:
            try:
                RacyPlans.gate.wait(timeout=0.5)
            except threading.BrokenBarrierError:
                pass
        return hit


def test_two_confirms_with_one_plan_id_send_once_and_the_other_is_a_clean_400():
    fake = SimpleNamespace(csrf="tok", plans=RacyPlans(), plan_at={}, sent=[])
    fake._json = lambda status, body: fake.sent.append((status, body))
    for helper in ("_plan_add", "_plan_drop_locked", "_plan_expire_locked"):  # the real plan bookkeeping, bound to the fake
        setattr(fake, helper, types.MethodType(getattr(ed.EditHandler, helper), fake))
    action = ["clear-order"]
    ed.EditHandler._confirm_gate(fake, {"preview": True}, action, "summary")
    pid = fake.sent[-1][1]["plan_id"]
    fake.sent.clear()

    RacyPlans.gate = threading.Barrier(2)
    results, errors = [], []

    def confirm():
        try:
            results.append(ed.EditHandler._confirm_gate(fake, {"plan_id": pid}, action, "summary"))
        except Exception as e:  # a raw ValueError from list.remove is the bug
            errors.append(e)

    try:
        threads = [threading.Thread(target=confirm) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
    finally:
        RacyPlans.gate = None

    assert not errors, f"a racing confirm raised: {errors!r}"
    assert sorted(results) == [False, True], results
    assert [s for s, _ in fake.sent] == [400], fake.sent
    assert fake.sent[0][1]["ok"] is False
