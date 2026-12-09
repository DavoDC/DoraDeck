"""Room cleaning write: plain-language refusal when Home Assistant answers HTTP 500. The post is always faked."""
import io
import urllib.error

import json

import pytest

import dreame_write as dw
import test_doradeck_edit as tde  # the editor server harness (start_mode, rcall, csrf_of), reused as-is

CFG = {"entity": "vacuum.dora_l40", "url": "http://ha.invalid", "token": "t"}
BUSY = ["cleaning", "returning", "segment_cleaning", "zone_cleaning", "spot_cleaning"]
BUSY_REFUSAL = "Dora is cleaning right now, so the setting was not sent. Try again when she is docked."


def test_http_500_says_dora_has_no_stored_settings_for_the_room():
    def fake_post(path, body):
        raise urllib.error.HTTPError(path, 500, "Internal Server Error", {}, io.BytesIO(b"KeyError: 7"))

    with pytest.raises(dw.WriteRefused) as info:
        dw.set_room_cleaning(CFG, 7, suction=1, cycles=1, post=fake_post)
    msg = str(info.value)
    assert "no stored settings" in msg, msg
    assert msg.startswith("Saved in DoraDeck, but Dora has no stored settings for this room yet.")
    assert "Open the room once in the Dreame app, then try again." in msg
    assert "KeyError: 7" in info.value.detail and "http: 500" in info.value.detail
    assert "sent:" in info.value.detail and "'segment_id': [7]" in info.value.detail


def test_robot_busy_is_true_only_for_the_cleaning_states():
    for state in BUSY:
        assert dw.robot_busy(state) is True, state
    for state in ["docked", "charging", "idle", "paused", "error", "unavailable", "", None]:
        assert dw.robot_busy(state) is False, state


def test_robot_busy_ignores_case_and_padding():
    assert dw.robot_busy("Cleaning") is True
    assert dw.robot_busy(" CLEANING ") is True


def test_robot_busy_never_raises_on_a_non_string_state():
    for state in [["cleaning"], {"state": "cleaning"}, None, 5]:
        assert dw.robot_busy(state) is False, state


@pytest.mark.parametrize("state", BUSY)
@pytest.mark.parametrize("mode", [None, 0])
def test_set_room_cleaning_refuses_while_busy_before_any_post(state, mode):
    sent = []
    with pytest.raises(dw.WriteRefused) as info:
        dw.set_room_cleaning(CFG, 7, suction=1, cycles=1, post=lambda p, b: sent.append(b), cleaning_mode=mode, robot_state=state)
    assert str(info.value) == BUSY_REFUSAL
    assert sent == []


@pytest.mark.parametrize("state", ["docked", None])
def test_set_room_cleaning_still_posts_when_docked_or_unknown(state):
    sent = []
    assert dw.set_room_cleaning(CFG, 7, suction=1, cycles=1, post=lambda p, b: sent.append(b), robot_state=state)["sent"] is True
    assert len(sent) == 1


def start_with_robot_state(tmp_path, monkeypatch, robot_state):
    """The editor server (start_mode) with only the vacuum's state swapped in its fixture copy."""
    src = json.loads(tde.FIXTURE.read_text("utf-8"))
    src["state"] = robot_state
    copy = tmp_path / "vacuum-state.json"
    copy.write_text(json.dumps(src), encoding="utf-8")
    monkeypatch.setattr(tde, "FIXTURE", copy)
    return tde.start_setting(tmp_path, monkeypatch, (2, 1))[0]


def test_room_edit_suction_while_cleaning_is_not_posted_and_says_why(tmp_path, monkeypatch):
    s = start_with_robot_state(tmp_path, monkeypatch, "cleaning")
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        status, _, out = tde.rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "suction", "value": 3}, {"X-CSRF": tde.csrf_of(s)})
        d = json.loads(out)
        assert status == 200 and d["ok"] is True and d["robot"] is False
        assert d["warning"] == BUSY_REFUSAL
        assert posted == []
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_mode_while_cleaning_is_refused_before_the_post(tmp_path, monkeypatch):
    s = start_with_robot_state(tmp_path, monkeypatch, "returning")
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        status, _, out = tde.rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "mode", "value": 0}, {"X-CSRF": tde.csrf_of(s)})
        assert status == 409 and json.loads(out)["error"] == BUSY_REFUSAL
        assert posted == []
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_suction_still_posts_when_docked(tmp_path, monkeypatch):
    s = start_with_robot_state(tmp_path, monkeypatch, "docked")
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        status, _, out = tde.rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "suction", "value": 3}, {"X-CSRF": tde.csrf_of(s)})
        assert status == 200 and json.loads(out)["robot"] is True
        assert len(posted) == 1
    finally:
        s.shutdown()
        s.server_close()
