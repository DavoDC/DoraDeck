"""Configurable allowed cleaning modes. Default and any bad config mean vacuum only. The post is always faked."""
import json
from pathlib import Path

import pytest

import dreame_sched as ds
import dreame_write as dw
import test_doradeck_edit as tde  # the editor server harness (FakeTransport, rcall, csrf_of), reused as-is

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


@pytest.mark.parametrize("mode", [0, 1])
@pytest.mark.parametrize("bad", [["bogus"], ["vacuum", "bogus"], "mop", "vacuum"])
def test_unknown_name_or_non_list_setting_is_refused_before_any_post(mode, bad):
    sent = []
    with pytest.raises(dw.WriteRefused) as info:
        _call(dict(CFG, allowed_cleaning_modes=bad), mode, sent)
    assert str(info.value) == "the allowed cleaning modes setting is not valid, so the mode was not sent"
    assert sent == []


def _editor_with_modes(tmp_path, monkeypatch, modes):
    """The editor server (as start_mode in test_doradeck_edit) with only allowed_cleaning_modes set in its settings."""
    import threading
    import planner
    import doradeck_edit as ed
    monkeypatch.setattr(planner, "load_config", lambda *a, **k: {"room_settings": {"Zone A": (2, 1)}})
    monkeypatch.setattr(planner, "set_room_setting", lambda name, su, cy, **k: {})
    state = json.loads(tde.FIXTURE.read_text("utf-8"))
    settings = dict(tde.SETTINGS, allowed_cleaning_modes=modes)
    srv = ed.make_server("127.0.0.1", 0, settings, None, transport=tde.FakeTransport(True), snapshot_dir=tmp_path,
                         loader=lambda: state, log_dir=tmp_path, map_source=lambda: (tde.CAMERA, tde.PNG))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


def test_room_writes_with_vacuum_and_mop_listed_never_post_a_mop_mode(tmp_path, monkeypatch):
    s = _editor_with_modes(tmp_path, monkeypatch, ["vacuum", "mop"])
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        headers = {"X-CSRF": tde.csrf_of(s)}
        status_mode, _, _ = tde.rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "mode", "value": 0}, headers)
        status_suction, _, _ = tde.rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "suction", "value": 3}, headers)
        assert status_mode == 200 and status_suction == 200
        assert posted, "the mode call should have reached the post"
        for _path, body in posted:
            assert "cleaning_mode" not in body or body["cleaning_mode"] == [0], body
    finally:
        s.shutdown()
        s.server_close()
