"""Configurable allowed cleaning modes. Default and any bad config mean vacuum only. The post is always faked."""
import json
from pathlib import Path

import pytest

import dreame_sched as ds
import dreame_write as dw

CFG = {"entity": "vacuum.dora_l40", "url": "http://ha.invalid", "token": "t"}
REPO_EXAMPLE = Path(__file__).parent.parent / "config" / "config.example.json"


def _with_modes(modes):
    return dict(CFG, allowed_cleaning_modes=modes)


def _call(settings, mode, sent, suction=1, cycles=1):
    return dw.set_room_cleaning(settings, 7, suction=suction, cycles=cycles,
                                post=lambda p, b: sent.append((p, b)), cleaning_mode=mode, robot_state="docked")


@pytest.mark.parametrize("mode", [1, 2, 3])
def test_missing_key_refuses_mop_modes_and_posts_nothing(mode):
    sent = []
    with pytest.raises(dw.WriteRefused):
        _call(CFG, mode, sent)
    assert sent == []


@pytest.mark.parametrize("mode", [1, 2, 3])
def test_vacuum_only_list_refuses_mop_modes_and_posts_nothing(mode):
    sent = []
    with pytest.raises(dw.WriteRefused):
        _call(_with_modes(["vacuum"]), mode, sent)
    assert sent == []


def test_mop_in_list_allows_mode_1_and_sends_it():
    sent = []
    _call(_with_modes(["vacuum", "mop"]), 1, sent)
    assert len(sent) == 1
    path, body = sent[0]
    assert path == dw.ROOM_SERVICE
    assert body["cleaning_mode"] == [1]
    assert body["segment_id"] == [7] and body["suction_level"] == [1] and body["repeats"] == [1]


def test_mop_in_list_still_refuses_mode_2_before_any_post():
    sent = []
    with pytest.raises(dw.WriteRefused):
        _call(_with_modes(["vacuum", "mop"]), 2, sent)
    assert sent == []


def test_vacuum_mode_still_sends_cleaning_mode_0():
    sent = []
    _call(_with_modes(["vacuum", "mop"]), 0, sent)
    assert sent[0][1]["cleaning_mode"] == [0]


@pytest.mark.parametrize("mode", [True, "1", 1.0])
def test_non_int_modes_are_refused_even_when_listed(mode):
    sent = []
    with pytest.raises(dw.WriteRefused):
        _call(_with_modes(["vacuum", "mop", "vacuum_and_mop", "mop_after_vacuum"]), mode, sent)
    assert sent == []


def test_allowed_mode_without_suction_or_cycles_is_still_refused():
    sent = []
    with pytest.raises(dw.WriteRefused):
        _call(_with_modes(["vacuum", "mop"]), 1, sent, suction=None)
    assert sent == []


@pytest.mark.parametrize("bad", ["vacuum", ["vacuum", "bogus"], [], None, 5, {"vacuum": 1}, [1, 2]])
def test_bad_config_falls_back_to_vacuum_only(tmp_path, monkeypatch, bad):
    for k in ("DORA_HA_URL", "DORA_HA_TOKEN", "DORA_HA_ENTITY"):
        monkeypatch.delenv(k, raising=False)
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"allowed_cleaning_modes": bad}), encoding="utf-8")
    assert ds.load_settings(cfg)["allowed_cleaning_modes"] == ["vacuum"]


def test_missing_key_in_file_falls_back_to_vacuum_only(tmp_path, monkeypatch):
    for k in ("DORA_HA_URL", "DORA_HA_TOKEN", "DORA_HA_ENTITY"):
        monkeypatch.delenv(k, raising=False)
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"ha_url": "http://ha.test:8123"}), encoding="utf-8")
    assert ds.load_settings(cfg)["allowed_cleaning_modes"] == ["vacuum"]


def test_load_settings_reads_a_valid_list_from_the_file(tmp_path, monkeypatch):
    for k in ("DORA_HA_URL", "DORA_HA_TOKEN", "DORA_HA_ENTITY"):
        monkeypatch.delenv(k, raising=False)
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"ha_url": "http://ha.test:8123", "allowed_cleaning_modes": ["vacuum", "mop"],
                               "allowed_cleaning_modes_help": "ignored text"}), encoding="utf-8")
    s = ds.load_settings(cfg)
    assert s["allowed_cleaning_modes"] == ["vacuum", "mop"]
    assert "allowed_cleaning_modes_help" not in s


def test_example_config_documents_vacuum_only_default():
    data = json.loads(REPO_EXAMPLE.read_text(encoding="utf-8"))
    assert data["allowed_cleaning_modes"] == ["vacuum"]
    assert "vacuum, mop, vacuum_and_mop, mop_after_vacuum" in data["allowed_cleaning_modes_help"]
