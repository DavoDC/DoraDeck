import json
from pathlib import Path

import pytest

import doradeck_web as web

FIXTURE = Path(__file__).parent / "fixtures" / "ha_state_sample.json"
SECRET = "test-token-XYZ-123"


def settings(url="http://127.0.0.1:1", token=SECRET):
    return {"url": url, "token": token, "entity": "vacuum.dora_l40"}


def test_fixture_payload_decodes_all_tasks():
    state = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data = web.build_payload(state, "vacuum.dora_l40", "fixture")
    assert data["robot"]["battery"] == 100 and data["robot"]["selected_map"] == "MapA"
    assert len(data["tasks"]) == 3


def test_placeholder_token_is_a_clear_error_and_never_echoed():
    placeholder = "YOUR_LONG_LIVED_TOKEN_HERE"
    with pytest.raises(web.SourceError) as e:
        web.load_raw_state(settings(token=placeholder), None)
    assert "ha_token is not set" in str(e.value)
    assert placeholder not in str(e.value)


def test_build_payload_names_rooms_from_selected_map():
    # Synthetic two-map rooms: ids 2 and 3 exist on both maps; MapB (placeholders) is listed last.
    rooms = {"MapA": [{"id": 2, "name": "Zone B"}, {"id": 3, "name": "Zone C"}],
             "MapB": [{"id": 2, "name": "Room 2"}, {"id": 3, "name": "Room 3"}]}
    opts = [str(2 | (0x11 << 8) | (2 << 16) | (0x43 << 24)), str(3 | (0x11 << 8) | (1 << 16) | (0x43 << 24))]
    attrs = {"friendly_name": "Dora L40", "selected_map": "MapA", "rooms": rooms,
             "schedule": [{"id": 1, "enabled": True, "invalid": False, "time": "13:00", "repeats": "1111111",
                           "once": False, "map_id": "1", "suction_level": 1, "water_volume": 0, "options": opts}]}
    data = web.build_payload({"state": "docked", "attributes": attrs}, "vacuum.dora_l40", "fixture")
    assert [r["name"] for r in data["tasks"][0]["rooms"]] == ["Zone B", "Zone C"]


def test_provenance_build_has_repo_sha_and_date():
    b = web.BUILD
    assert b["repo"] == "DoraDeck"
    assert b["sha"]
    assert b["date"]


def test_source_has_no_ha_write_call():
    src = Path(web.__file__).read_text(encoding="utf-8")
    assert "api/services" not in src
    assert "data=" not in src
    assert "method=" not in src
    assert "/api/states/" in src


# --- offline robot (BL-7): unavailable must not look like an empty schedule ---

def _offline_state():
    return {"state": "unavailable", "attributes": {"friendly_name": "Dora"}}


def test_unavailable_robot_is_flagged_offline_in_payload():
    p = web.build_payload(_offline_state(), "vacuum.dora_l40", "home_assistant")
    assert p["offline"] is True and p["tasks"] == []


def test_online_robot_is_not_flagged_offline():
    state = json.loads(FIXTURE.read_text(encoding="utf-8"))
    p = web.build_payload(state, "vacuum.dora_l40", "fixture")
    assert p["offline"] is False


def test_online_robot_without_a_schedule_attribute_is_not_offline():
    """A docked, reachable robot whose schedule attribute is momentarily absent must not show the grey offline message."""
    p = web.build_payload({"state": "docked", "attributes": {"friendly_name": "Dora"}}, "vacuum.dora_l40", "home_assistant")
    assert p["offline"] is False and p["schedule_missing"] is True and p["tasks"] == []


def test_schedule_payload_has_robot_name():
    from doradeck_web import build_payload
    import inspect
    assert '"name"' in inspect.getsource(build_payload)


def test_robot_name_collapses_repeated_ha_friendly_name():
    from doradeck_web import robot_name
    assert robot_name({"friendly_name": "Dora L40+  Dora L40+"}) == "Dora L40+"
    assert robot_name({"friendly_name": "Dora"}) == "Dora"
    assert robot_name({}) == "Dora"


def test_intensive_carpet_cleaning_is_a_read_only_setting():
    state = {"state": "docked", "attributes": {"intensive_carpet_cleaning": True, "schedule": []}}
    p = web.build_payload(state, "vacuum.dora_l40", "fixture")
    assert p["robot_settings"]["intensive_carpet_cleaning"] is True


def test_load_raw_state_refuses_a_bad_fixture_and_a_missing_token(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(web.SourceError, match="fixture"):
        web.load_raw_state({}, str(bad))
    with pytest.raises(web.SourceError, match="not set"):
        web.load_raw_state({"token": ""})
    with pytest.raises(web.SourceError, match="not set"):
        web.load_raw_state({"token": web.PLACEHOLDER_TOKEN})


def test_load_raw_state_turns_network_failures_into_plain_errors(monkeypatch):
    import urllib.error
    s = {"token": "t", "url": "http://ha.invalid", "entity": "vacuum.x"}

    def http_err(*a):
        raise urllib.error.HTTPError("u", 401, "no", {}, None)

    monkeypatch.setattr(web.ds, "ha_get", http_err)
    with pytest.raises(web.SourceError, match="HTTP 401"):
        web.load_raw_state(s)

    def os_err(*a):
        raise OSError("down")

    monkeypatch.setattr(web.ds, "ha_get", os_err)
    with pytest.raises(web.SourceError, match="OSError"):
        web.load_raw_state(s)
    monkeypatch.setattr(web.ds, "ha_get", lambda *a: {"state": "docked"})
    assert web.load_raw_state(s) == {"state": "docked"}


def test_load_raw_state_turns_a_cut_off_response_into_a_plain_error(monkeypatch):
    import http.client
    s = {"token": "t", "url": "http://ha.invalid", "entity": "vacuum.x"}

    def cut_off(*a):
        raise http.client.IncompleteRead(b"partial", 100)

    monkeypatch.setattr(web.ds, "ha_get", cut_off)
    with pytest.raises(web.SourceError, match="IncompleteRead"):
        web.load_raw_state(s)


def test_schedule_key_skips_the_bool_flag_and_finds_other_names():
    assert web._schedule_key({"schedule": "x", "scheduled_clean": True}) == "schedule"
    assert web._schedule_key({"scheduled_clean": True, "my_schedule": []}) == "my_schedule"
    assert web._schedule_key({"scheduled_clean": True}) is None
    assert web._pick({"Foo_Bar": 1}, "foo", "bar") == "Foo_Bar" and web._pick({"a": 1}, "z") is None


def test_robot_name_shows_a_doubled_friendly_name_once():
    assert web.robot_name({"friendly_name": "Dora L40+  Dora L40+"}) == "Dora L40+"
    assert web.robot_name({"friendly_name": "Dora One"}) == "Dora One"
    assert web.robot_name({}) == "Dora"


def _fixture_state():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_robot_info_has_fixture_values_and_no_network_identity():
    state = _fixture_state()
    info = web.build_payload(state, "vacuum.dora_l40", "fixture")["robot_info"]
    assert info["cleaning_count"] == 57 and info["total_cleaned_area"] == 412 and info["total_cleaning_time"] == 9120
    assert info["rssi"] == -60 and info["map_count"] == 1 and info["maps"] == ["MapA"]
    assert info["dust_bag_status"] == "normal" and info["auto_empty_status"] == "idle"
    assert info["main_brush_time_left"] == 120 and info["startup_method"] == "app"
    ap = state["attributes"]["ap"]
    dumped = json.dumps(info)
    for secret in (ap["ssid"], ap["bssid"], ap["ip"]):
        assert secret not in dumped


def test_robot_info_omits_absent_attrs():
    p = web.build_payload({"state": "docked", "attributes": {"friendly_name": "Dora"}}, "vacuum.dora_l40", "fixture")
    assert p["robot_info"] == {}


def test_robot_info_dnd_list_and_rssi_only_when_int():
    attrs = {"dnd": [], "ap": {"ssid": "X", "rssi": "bad"}}
    info = web.build_payload({"state": "docked", "attributes": attrs}, "e", "fixture")["robot_info"]
    assert info == {"dnd": []}


def test_payload_carries_mop_pad_wear_and_state_since():
    state = {"state": "docked", "last_changed": "2026-12-13T07:26:08+00:00",
             "attributes": {"mop_pad_left": 100, "battery_level": 90}}
    p = web.build_payload(state, "vacuum.dora_l40", "live")
    assert p["robot_settings"]["mop_pad_left"] == 100
    assert p["robot"]["since"] == "2026-12-13T07:26:08+00:00"
    assert "since" not in web.build_payload({"state": "docked", "attributes": {}}, "e", "live")["robot"] or \
        web.build_payload({"state": "docked", "attributes": {}}, "e", "live")["robot"]["since"] is None
