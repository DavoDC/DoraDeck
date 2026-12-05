import json

import dreame_sched as d

# Synthetic fixture built from the documented format (NOT a real robot string).
RAW = "1-1-13:00-1111111-1-1-1-0-0;2-2-14:00-0100000-1-1-1-0-0;3-3-09:00-0000001-0-1-2-1-5,6"


def test_parse_count_and_fields():
    t = d.parse_schedule(RAW)
    assert len(t) == 3
    assert t[0]["time"] == "13:00" and t[0]["enabled"] and t[0]["repeats"] == "1111111"
    assert t[2]["invalid"] and t[2]["once"] and t[2]["options"] == ["5", "6"]


def test_parse_ignores_garbage():
    assert d.parse_schedule("") == []
    assert d.parse_schedule("abc;1-2-3") == []


def test_check_flags_global_clean_and_wrong_time():
    p = d.check_plan(d.parse_schedule(RAW))
    assert any("Global cleaning" in x for x in p)


def test_check_empty():
    assert d.check_plan([]) == ["no tasks on the robot"]


def test_load_config_reads_repo_config(tmp_path, monkeypatch):
    for k in ("DORA_HA_URL", "DORA_HA_TOKEN", "DORA_HA_ENTITY"):
        monkeypatch.delenv(k, raising=False)
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"ha_url": "http://ha.test:8123", "ha_token": "tok123",
                               "entity_id": "vacuum.test"}), encoding="utf-8")
    s = d.load_settings(cfg)
    assert s == {"url": "http://ha.test:8123", "token": "tok123", "entity": "vacuum.test"}


def test_env_overrides_config(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"ha_url": "http://a", "ha_token": "file-tok",
                               "entity_id": "vacuum.file"}), encoding="utf-8")
    monkeypatch.setenv("DORA_HA_TOKEN", "env-tok")
    monkeypatch.setenv("DORA_HA_URL", "http://b")
    monkeypatch.setenv("DORA_HA_ENTITY", "vacuum.env")
    s = d.load_settings(cfg)
    assert s == {"url": "http://b", "token": "env-tok", "entity": "vacuum.env"}


def test_missing_config_falls_back_to_defaults(tmp_path, monkeypatch):
    for k in ("DORA_HA_URL", "DORA_HA_TOKEN", "DORA_HA_ENTITY"):
        monkeypatch.delenv(k, raising=False)
    s = d.load_settings(tmp_path / "absent.json")
    assert s == {"url": "http://localhost:8123", "token": None, "entity": "vacuum.dora_l40"}


# Verified 2026-12-06 against the real robot. Hex 0x43021102 = 1124208898 (room 2, count 2).
ROOMS = {"MapName": [{"id": 2, "name": "Kitchen"}, {"id": 9, "name": "Living Room"},
                     {"id": 10, "name": "Dining Table"}, {"id": 11, "name": "Entrance"},
                     {"id": 13, "name": "Master Bedroom"}]}


def test_tasks_from_live_list_shape():
    # Live HA attribute `schedule` is a list of dicts (checked 2026-12-05), not a raw string.
    live = [{"id": 12, "enabled": True, "invalid": False, "time": "14:00", "repeats": "1000000",
             "once": False, "map_id": "1", "suction_level": 0, "water_volume": 0,
             "options": ["1124143370"]},
            {"id": 9, "enabled": False, "invalid": False, "time": "09:00", "repeats": "10",
             "once": True, "map_id": "0", "suction_level": 2, "water_volume": 5, "options": None}]
    t = d.tasks_from_attribute(live)
    assert [x["id"] for x in t] == [12, 9]
    assert t[0]["repeats"] == "1000000" and t[0]["options"] == ["1124143370"] and t[0]["suction"] == 0
    assert t[1]["repeats"] == "0000010" and t[1]["options"] is None and t[1]["once"] is True
    assert t[1]["enabled"] is False and t[1]["suction"] == 2


def test_tasks_from_attribute_accepts_raw_string_too():
    assert d.tasks_from_attribute("1-1-13:00-1111111-1-1-0-0-0")[0]["time"] == "13:00"
    assert d.tasks_from_attribute(None) == []


def test_repeats_to_days_sunday_first():
    assert d.repeats_to_days("1000000") == ["Sun"]
    assert d.repeats_to_days("0100000") == ["Mon"]
    assert d.repeats_to_days("0000001") == ["Sat"]
    assert d.repeats_to_days("1111111") == ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    assert d.repeats_to_days("0000000") == []


def test_repeats_to_days_rejects_bad_mask():
    import pytest
    with pytest.raises(ValueError):
        d.repeats_to_days("111")


def test_decode_options_global_when_null():
    o = d.decode_options(None, ROOMS)
    assert o["global"] is True and o["rooms"] == [] and o["room_count"] == 0


def test_decode_options_two_rooms_daily_fixture():
    t = d.parse_schedule("5-1-13:00-1111111-1-1-0-0-1124208898,1124208907")[0]
    o = d.decode_options(t["options"], ROOMS)
    assert o["global"] is False
    assert [r["name"] for r in o["rooms"]] == ["Kitchen", "Entrance"]
    assert [r["id"] for r in o["rooms"]] == [2, 11]
    assert o["room_count"] == 2
    assert o["flags"] == "0x11"


def test_decode_options_sunday_single_room_fixture():
    t = d.parse_schedule("12-1-14:00-1000000-1-1-0-0-1124143370")[0]
    o = d.decode_options(t["options"], ROOMS)
    assert [r["name"] for r in o["rooms"]] == ["Dining Table"]
    assert o["room_count"] == 1
    assert d.repeats_to_days(t["repeats"]) == ["Sun"]


def test_decode_options_unknown_room_id_keeps_number():
    o = d.decode_options(["1124208899"], {"MapName": []})
    assert o["rooms"] == [{"id": 3, "name": "Room 3"}]


def test_global_fixture_task_is_global():
    t = d.parse_schedule("11-1-14:00-0100000-1-0-0-0-0")[0]
    assert d.decode_options(t["options"], ROOMS)["global"] is True
    assert d.repeats_to_days(t["repeats"]) == ["Mon"]
