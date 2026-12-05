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
