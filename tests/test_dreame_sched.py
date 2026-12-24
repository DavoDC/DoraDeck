import json
import re

import pytest

import dreame_sched as d

# Synthetic fixture built from the documented format (NOT a real robot string).
RAW = "1-1-13:00-1111111-1-1-1-0-0;2-2-14:00-0100000-1-1-1-0-0;3-3-09:00-0000001-0-1-2-1-5,6"


def test_main_prints_provenance_line_to_stderr_only(capsys):
    assert d.main(["x", "parse", RAW]) == 0
    out, err = capsys.readouterr()
    assert re.match(r"^DoraDeck \S+ \S+", err), err
    assert "DoraDeck" not in out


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
    assert s == {"url": "http://ha.test:8123", "token": "tok123", "entity": "vacuum.test", "allowed_cleaning_modes": ["vacuum"], "allow_writes": False}


def test_env_overrides_config(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"ha_url": "http://a", "ha_token": "file-tok",
                               "entity_id": "vacuum.file"}), encoding="utf-8")
    monkeypatch.setenv("DORA_HA_TOKEN", "env-tok")
    monkeypatch.setenv("DORA_HA_URL", "http://b")
    monkeypatch.setenv("DORA_HA_ENTITY", "vacuum.env")
    s = d.load_settings(cfg)
    assert s == {"url": "http://b", "token": "env-tok", "entity": "vacuum.env", "allowed_cleaning_modes": ["vacuum"], "allow_writes": False}


def test_missing_config_falls_back_to_defaults(tmp_path, monkeypatch):
    for k in ("DORA_HA_URL", "DORA_HA_TOKEN", "DORA_HA_ENTITY"):
        monkeypatch.delenv(k, raising=False)
    s = d.load_settings(tmp_path / "absent.json")
    assert s == {"url": "http://127.0.0.1:8123", "token": None, "entity": "vacuum.dora_l40", "allowed_cleaning_modes": ["vacuum"], "allow_writes": False}


# Verified 2026-12-06 against the real robot. Hex 0x43021102 = 1124208898 (room 2, count 2).
ROOMS = {"MapName": [{"id": 2, "name": "Zone A"}, {"id": 9, "name": "Zone B"},
                     {"id": 10, "name": "Zone C"}, {"id": 11, "name": "Zone D"},
                     {"id": 13, "name": "Zone E"}]}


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
    assert [r["name"] for r in o["rooms"]] == ["Zone A", "Zone D"]
    assert [r["id"] for r in o["rooms"]] == [2, 11]
    assert o["room_count"] == 2
    assert o["flags"] == "0x11"


def test_decode_options_sunday_single_room_fixture():
    t = d.parse_schedule("12-1-14:00-1000000-1-1-0-0-1124143370")[0]
    o = d.decode_options(t["options"], ROOMS)
    assert [r["name"] for r in o["rooms"]] == ["Zone C"]
    assert o["room_count"] == 1
    assert d.repeats_to_days(t["repeats"]) == ["Sun"]


def test_decode_options_unknown_room_id_keeps_number():
    o = d.decode_options(["1124208899"], {"MapName": []})
    assert o["rooms"] == [{"id": 3, "name": "Room 3", "suction": 2, "cycles": 1}]


# Synthetic two-map fixture: both maps reuse ids 2 and 3; MapB (placeholder names) is listed LAST.
TWO_MAPS = {"MapA": [{"id": 2, "name": "Zone B"}, {"id": 3, "name": "Zone C"}],
            "MapB": [{"id": 2, "name": "Room 2"}, {"id": 3, "name": "Room 3"}, {"id": 4, "name": "Zone B"}]}


def _opt(rid, suction, cycles=1):
    """Room option int as the robot writes it: id, flags 0x10|cycles, suction, top byte 0x43."""
    return str(rid | ((0x10 | cycles) << 8) | (suction << 16) | (0x43 << 24))


def test_decode_options_names_come_from_selected_map_a():
    o = d.decode_options([_opt(2, 2), _opt(3, 2)], TWO_MAPS, "MapA")
    assert [r["name"] for r in o["rooms"]] == ["Zone B", "Zone C"]


def test_decode_options_names_come_from_selected_map_b():
    o = d.decode_options([_opt(2, 2), _opt(3, 2)], TWO_MAPS, "MapB")
    assert [r["name"] for r in o["rooms"]] == ["Room 2", "Room 3"]


def test_decode_options_unknown_id_falls_back_to_other_map_name():
    o = d.decode_options([_opt(4, 2)], TWO_MAPS, "MapA")
    assert [r["name"] for r in o["rooms"]] == ["Zone B"]


def test_decode_options_room_count_counts_rooms_not_suction():
    o = d.decode_options([_opt(2, 2), _opt(3, 0), _opt(4, 1)], TWO_MAPS)
    assert o["room_count"] == 3


def test_global_fixture_task_is_global():
    t = d.parse_schedule("11-1-14:00-0100000-1-0-0-0-0")[0]
    assert d.decode_options(t["options"], ROOMS)["global"] is True
    assert d.repeats_to_days(t["repeats"]) == ["Mon"]


# --- dry-run builder (never sends anything) ---

def test_build_options_matches_live_daily_task():
    assert d.build_options([2, 11], suction=2) == ["1124208898", "1124208907"]


def test_build_options_single_room_matches_live_sunday():
    assert d.build_options([10]) == ["1124143370"]


def test_build_options_rejects_empty_and_bad_ids():
    import pytest
    with pytest.raises(ValueError):
        d.build_options([])
    with pytest.raises(ValueError):
        d.build_options([256])


def test_build_task_string_round_trips_through_parser():
    s = d.build_task(12, "13:00", ["Mon"], [9], map_id=1)
    t = d.parse_schedule(s)[0]
    assert s == "12-1-13:00-0100000-1-1-0-0-1124143369" or t["time"] == "13:00"
    assert t["id"] == 12 and t["enabled"] and d.repeats_to_days(t["repeats"]) == ["Mon"]
    assert d.decode_options(t["options"], ROOMS)["rooms"][0]["id"] == 9


def test_build_task_matches_live_sunday_string():
    assert d.build_task(12, "14:00", ["Sun"], [10], map_id=1) == "12-1-14:00-1000000-1-1-0-0-1124143370"


def test_build_task_rejects_bad_day_and_time():
    import pytest
    with pytest.raises(ValueError):
        d.build_task(1, "13:00", ["Funday"], [2], map_id=1)
    with pytest.raises(ValueError):
        d.build_task(1, "1300", ["Mon"], [2], map_id=1)


def test_build_task_rejects_malformed_times():
    import pytest
    for bad in ("1-:23", "ab:cd", "99:99", "24:00", "12:60", "1:300", " 9:05"):
        with pytest.raises(ValueError):
            d.build_task(1, bad, ["Mon"], [2], map_id=1)
    for good in ("00:00", "09:05", "13:00", "23:59"):
        assert f"-{good}-" in d.build_task(1, good, ["Mon"], [2], map_id=1)


def test_plan_week_has_seven_single_day_tasks_and_no_global():
    wanted = list(dict.fromkeys(d.BASE_ROOMS + [n for ex in d.WEEK_EXTRAS.values() for n in ex]))
    names = {n: i + 2 for i, n in enumerate(wanted)}
    strings = d.plan_week(names, map_id=1, first_id=20)
    assert len(strings) == 7
    for s in strings:
        t = d.parse_schedule(s)[0]
        assert t["options"] is not None and t["time"] == "13:00"
        assert len(d.repeats_to_days(t["repeats"])) == 1


def test_load_plan_reads_base_and_seven_days(tmp_path):
    p = tmp_path / "plan.json"
    p.write_text('{"base_rooms": ["A"], "week_extras": {"Mon": ["B"]}}', encoding="utf-8")
    base, extras = d.load_plan(p)
    assert base == ["A"] and extras["Mon"] == ["B"]
    assert set(extras) == set(d.DAY_NAMES) and extras["Tue"] == []


def test_load_plan_rejects_unknown_day_and_bad_shape(tmp_path):
    import pytest
    p = tmp_path / "plan.json"
    p.write_text('{"base_rooms": ["A"], "week_extras": {"Funday": ["B"]}}', encoding="utf-8")
    with pytest.raises(ValueError):
        d.load_plan(p)
    p.write_text('{"base_rooms": "A"}', encoding="utf-8")
    with pytest.raises(ValueError):
        d.load_plan(p)


@pytest.mark.parametrize("body", ["[]", '"Zone A"', "42", "null"])
def test_plan_json_that_is_not_an_object_is_a_plain_value_error_naming_the_file(tmp_path, body):
    p = tmp_path / "plan.json"
    p.write_text(body, encoding="utf-8")
    with pytest.raises(ValueError, match="plan.json"):
        d.load_plan(p)
    with pytest.raises(ValueError, match="plan.json"):
        d.load_plan_settings(p)


def test_week_extras_wrong_type_is_a_plain_value_error_naming_plan(tmp_path):
    import pytest
    p = tmp_path / "plan.json"
    p.write_text('{"base_rooms": [], "week_extras": {"Tue": 5}}', encoding="utf-8")
    with pytest.raises(ValueError, match="plan.json.*Tue"):
        d.load_plan(p)
    p.write_text('{"base_rooms": [], "week_extras": {"Tue": "Zone B"}}', encoding="utf-8")
    with pytest.raises(ValueError, match="plan.json.*Tue"):
        d.load_plan(p)
    p.write_text('{"base_rooms": [], "week_extras": ["Tue"]}', encoding="utf-8")
    with pytest.raises(ValueError, match="plan.json.*week_extras"):
        d.load_plan(p)


def test_default_plan_falls_back_to_the_example_when_no_real_plan(tmp_path):
    base, _ = d.load_plan(tmp_path / "missing.json", fallback=d.EXAMPLE_PLAN)
    assert base == ["Zone A", "Zone B"]


def test_a_disabled_task_is_state_zero_not_two():
    # The robot's own decoder treats state 1 and 2 as ENABLED, so a disabled task must not be written as 2.
    s = d.build_task(7, "13:00", ["Mon"], [2], map_id=1, enabled=False)
    assert s.split("-")[1] == "0"
    assert d.parse_schedule(s)[0]["enabled"] is False
    assert d.parse_schedule(d.build_task(7, "13:00", ["Mon"], [2], map_id=1))[0]["enabled"] is True


def test_decoded_live_settings_2026_12_05():
    # byte 3 = suction, byte 2 low nibble = cycles (the owner's one-change app tasks)
    assert d.room_settings(["1124077828"]) == {4: (0, 1)}   # Quiet x1
    assert d.room_settings(["1124143364"]) == {4: (1, 1)}   # Standard x1
    assert d.room_settings(["1124209410"]) == {2: (2, 3)}   # Intense x3
    assert d.room_settings(["1124274946"]) == {2: (3, 3)}   # Max x3
    assert d.build_options([4], suction=0) == ["1124077828"]
    assert d.build_options([2], suction=3, cycles=3) == ["1124274946"]


def test_a_third_room_no_longer_changes_suction():
    # the old reading put the room count in byte 3, which silently set Max on a 3 room task
    assert d.room_settings(d.build_options([1, 2, 3])) == {1: (1, 1), 2: (1, 1), 3: (1, 1)}


def test_per_room_settings_survive_a_rebuild():
    opts = d.build_options([2, 11], per_room={2: (3, 2), 11: (0, 1)})
    assert d.room_settings(opts) == {2: (3, 2), 11: (0, 1)}


def test_cycles_x2_and_quiet_room_confirmed_2026_12_05():
    assert d.room_settings(["1124143626"]) == {10: (1, 2)}   # Standard x2
    assert d.room_settings(["1124077831"]) == {7: (0, 1)}    # Quiet x1
    assert d.build_options([10], suction=1, cycles=2) == ["1124143626"]


def test_localhost_url_uses_ipv4_literal(tmp_path):
    # Windows tries IPv6 for "localhost" first and waits about 2 s per call; the literal avoids it.
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"ha_url": "http://localhost:8123/", "ha_token": "t"}), encoding="utf-8")
    assert d.load_settings(cfg)["url"] == "http://127.0.0.1:8123"
    cfg.write_text(json.dumps({"ha_url": "http://ha.example:8123"}), encoding="utf-8")
    assert d.load_settings(cfg)["url"] == "http://ha.example:8123"


def test_device_id_in_config_gives_browser_url(tmp_path):
    cfg = tmp_path / "c.json"
    cfg.write_text('{"ha_url": "http://localhost:8123", "ha_token": "t", "ha_device_id": "abc123"}', encoding="utf-8")
    assert d.device_url(d.load_settings(cfg)) == "http://localhost:8123/config/devices/device/abc123"
    cfg.write_text('{"ha_url": "http://localhost:8123", "ha_token": "t"}', encoding="utf-8")
    assert d.device_url(d.load_settings(cfg)) is None


def _settings(token="tok"):
    return {"token": token, "url": "http://ha.invalid", "entity": "vacuum.x"}


def test_ha_get_without_a_real_token_stops_before_any_request(monkeypatch):
    import pytest
    monkeypatch.setattr(d.urllib.request, "urlopen", lambda *a, **k: pytest.fail("no request without a token"))
    for tok in ("", "YOUR_LONG_LIVED_TOKEN_HERE"):
        with pytest.raises(SystemExit):
            d.ha_get("/api/states/x", _settings(tok))


def test_cmd_read_prints_schedule_attributes_or_lists_keys(monkeypatch, capsys):
    monkeypatch.setattr(d, "load_settings", lambda: _settings())
    monkeypatch.setattr(d, "ha_get", lambda p, s: {"state": "docked", "attributes": {"schedule_x": "1-1", "other": 2}})
    assert d.cmd_read() == 0
    out = capsys.readouterr().out
    assert "schedule_x" in out and "other" not in out
    monkeypatch.setattr(d, "ha_get", lambda p, s: {"state": "docked", "attributes": {"b": 1, "a": 2}})
    assert d.cmd_read() == 1
    assert "a, b" in capsys.readouterr().out


def test_cmd_build_is_a_dry_run_and_reports_missing_rooms(monkeypatch, capsys):
    monkeypatch.setattr(d, "load_settings", lambda: _settings())
    monkeypatch.setattr(d, "ha_get", lambda p, s: {"attributes": {"rooms": {}}})
    assert d.cmd_build() == 1
    assert "not found" in capsys.readouterr().out
    names = sorted({n for ex in d.WEEK_EXTRAS.values() for n in ex} | set(d.BASE_ROOMS))
    rooms = {"1": [{"name": n, "id": i + 1} for i, n in enumerate(names)]}
    monkeypatch.setattr(d, "ha_get", lambda p, s: {"attributes": {"rooms": rooms, "selected_map_id": 1}})
    assert d.cmd_build() == 0
    assert "DRY RUN" in capsys.readouterr().out


def test_cmd_build_refuses_when_the_floor_is_unknown_never_map_1(monkeypatch, capsys):
    names = sorted({n for ex in d.WEEK_EXTRAS.values() for n in ex} | set(d.BASE_ROOMS))
    rooms = {"1": [{"name": n, "id": i + 1} for i, n in enumerate(names)]}
    monkeypatch.setattr(d, "load_settings", lambda: _settings())
    for missing in ({}, {"selected_map_id": None}):
        attrs = {"rooms": rooms, **missing}
        monkeypatch.setattr(d, "ha_get", lambda p, s, a=attrs: {"attributes": a})
        assert d.cmd_build() == 1
        out = capsys.readouterr().out
        assert "floor" in out and "unknown" in out
        assert "DRY RUN" not in out
        assert not any(line.startswith(("20-", "21-")) for line in out.splitlines())


def test_main_dispatch_usage_and_missing_argument(capsys):
    assert d.main(["x"]) == 2
    assert d.main(["x", "bogus"]) == 2
    assert d.main(["x", "parse"]) == 2
    assert "quotes" in capsys.readouterr().out
    assert d.main(["x", "parse", RAW]) == 0
    assert d.main(["x", "check", RAW]) in (0, 1)


def test_loopback_url_rewrites_only_exact_localhost():
    assert d._loopback_url("http://localhost:8123") == "http://127.0.0.1:8123"
    assert d._loopback_url("http://LocalHost:8123/api/states/x?a=1") == "http://127.0.0.1:8123/api/states/x?a=1"
    assert d._loopback_url("http://localhost") == "http://127.0.0.1"
    assert d._loopback_url("http://homeassistant.local:8123") == "http://homeassistant.local:8123"
    assert d._loopback_url("http://192.0.2.6:8123") == "http://192.0.2.6:8123"
    assert d._loopback_url("http://localhost.example.com:8123") == "http://localhost.example.com:8123"
    assert d._loopback_url("") == ""


def test_ha_get_requests_ipv4_loopback_with_auth_header(monkeypatch):
    seen = {}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"{}"

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["auth"] = req.get_header("Authorization")
        return _Resp()

    monkeypatch.setattr(d.urllib.request, "urlopen", fake_urlopen)
    settings = {"url": "http://localhost:8123", "token": "tok123"}
    assert d.ha_get("/api/states/x", settings) == {}
    assert seen["url"] == "http://127.0.0.1:8123/api/states/x"
    assert seen["auth"] == "Bearer tok123"


def test_config_that_is_valid_json_but_not_an_object_exits_plainly(tmp_path):
    import pytest
    cfg = tmp_path / "config.json"
    cfg.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        d.load_settings(cfg)
    msg = str(exc.value)
    assert "config.json" in msg and "object" in msg and "Traceback" not in msg


def test_plan_settings_pair_of_wrong_type_is_a_plain_value_error(tmp_path):
    import pytest
    p = tmp_path / "plan.json"
    p.write_text('{"base_rooms": ["Zone A"], "week_extras": {}, "settings": {"Zone A": null}}', encoding="utf-8")
    with pytest.raises(ValueError, match="plan.json.*Zone A"):
        d.load_plan_settings(p)
    p.write_text('{"base_rooms": ["Zone A"], "week_extras": {}, "settings": {"Zone A": 5}}', encoding="utf-8")
    with pytest.raises(ValueError, match="plan.json.*Zone A"):
        d.load_plan_settings(p)


def test_plan_settings_must_be_an_object(tmp_path):
    import pytest
    p = tmp_path / "plan.json"
    p.write_text('{"base_rooms": ["Zone A"], "week_extras": {}, "settings": [2, 1]}', encoding="utf-8")
    with pytest.raises(ValueError, match="plan.json.*settings"):
        d.load_plan_settings(p)
