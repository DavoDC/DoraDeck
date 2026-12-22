"""A robot write that times out says the result is unknown, and the container script never reaches an error.

Every transport here is faked: subprocess.run is replaced, and no docker, Home Assistant or robot is called.
"""
import http.client
import io
import socket
import ssl
import subprocess
import urllib.error
from pathlib import Path

import pytest

import dreame_write as w

EXISTING = "5-1-13:00-1111111-1-1-0-0-1124208898,1124208907;12-1-14:00-1000000-1-1-0-0-1124143370"
NEW = "20-1-13:00-0100000-1-1-0-0-1124143369"
SCRIPT = (Path(__file__).parent.parent / "scripts" / "ha_container_write.py").read_text(encoding="utf-8")
LONGEST_LINE = max(SCRIPT.splitlines(), key=len)
UNKNOWN = "result is unknown"


def _hang(cmd, **kw):
    raise subprocess.TimeoutExpired(cmd, kw.get("timeout", 60))


def _docker_argv(mode):
    return ["docker", "exec", "-i", "homeassistant", "python", "-I", "-c", SCRIPT, mode]


def _all_text(err):
    """Everything an error can carry into a log or popup: its message, detail, repr and the whole cause chain."""
    parts, cur, seen = [], err, set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        parts += [str(cur), getattr(cur, "detail", "") or "", repr(cur)]
        cur = cur.__cause__ or cur.__context__
    return "\n".join(parts)


def _assert_unknown_and_no_script(err):
    shown = str(err)
    assert UNKNOWN in shown, shown
    assert "nothing was written" not in shown, shown
    text = _all_text(err)
    assert SCRIPT not in text
    assert LONGEST_LINE not in text


@pytest.fixture
def live_container(monkeypatch):
    monkeypatch.setattr(w.ContainerTransport, "ENABLED", True)
    monkeypatch.setattr(w.subprocess, "run", _hang)


def test_a_timed_out_container_send_says_the_result_is_unknown_and_never_echoes_the_script(tmp_path, live_container):
    with pytest.raises(w.WriteRefused) as ex:
        w.apply_changes([NEW], [], EXISTING, w.ContainerTransport(), snapshot_dir=tmp_path)
    _assert_unknown_and_no_script(ex.value)


def test_a_timed_out_container_delete_in_action_mode_says_the_result_is_unknown(tmp_path, live_container):
    with pytest.raises(w.WriteRefused) as ex:
        w.apply_changes([], [12], EXISTING, w.ContainerTransport(), snapshot_dir=tmp_path, delete_mode="action")
    _assert_unknown_and_no_script(ex.value)


def test_a_timed_out_single_task_write_says_the_result_is_unknown(tmp_path, live_container):
    approval = tmp_path / "WRITE_APPROVED"
    approval.write_text(NEW + "\n", encoding="utf-8")
    with pytest.raises(w.WriteRefused) as ex:
        w.apply_task(NEW, EXISTING, w.ContainerTransport(), approval_file=approval, snapshot_dir=tmp_path / "snaps")
    _assert_unknown_and_no_script(ex.value)


class TimeoutWithScriptInArgv:
    """A fake transport whose timeout carries the whole container script in its argv, as subprocess does."""
    def send(self, value):
        raise subprocess.TimeoutExpired(_docker_argv("write"), 60)

    def read(self):
        raise AssertionError("never read after a timed-out send")


def test_a_timeout_from_any_transport_is_unknown_and_its_argv_never_reaches_the_error(tmp_path):
    with pytest.raises(w.WriteRefused) as ex:
        w.apply_changes([NEW], [], EXISTING, TimeoutWithScriptInArgv(), snapshot_dir=tmp_path)
    _assert_unknown_and_no_script(ex.value)


class PlainTimeout:
    def send(self, value):
        raise TimeoutError("timed out waiting for the robot")

    def read(self):
        raise AssertionError("never read after a timed-out send")


def test_a_plain_timeout_is_unknown_not_nothing_written(tmp_path):
    with pytest.raises(w.WriteRefused) as ex:
        w.apply_changes([NEW], [], EXISTING, PlainTimeout(), snapshot_dir=tmp_path)
    shown = str(ex.value)
    assert UNKNOWN in shown and "nothing was written" not in shown, shown


# 1. A timed-out sync with deletes is WriteUnknown and keeps the delete detail the generic failure branch gives.
RAW_12 = "12-1-14:00-1000000-1-1-0-0-1124143370"


def test_a_timed_out_delete_is_a_write_unknown_that_keeps_the_raw_strings_to_re_enter(tmp_path, live_container):
    with pytest.raises(w.WriteUnknown) as ex:
        w.apply_changes([], [12], EXISTING, w.ContainerTransport(), snapshot_dir=tmp_path, delete_mode="action")
    assert isinstance(ex.value, w.WriteRefused)
    assert "may or may not have reached the robot" in str(ex.value), str(ex.value)
    assert "may be deleted" in ex.value.detail, ex.value.detail
    assert RAW_12 in ex.value.detail, ex.value.detail
    _assert_unknown_and_no_script(ex.value)


# 2. A READ timeout falls back to the Home Assistant value and never claims a write may have happened.
def test_a_read_timeout_falls_back_to_the_home_assistant_value_and_claims_no_write(monkeypatch, capsys):
    monkeypatch.setattr(w.ContainerTransport, "ENABLED", True)
    monkeypatch.setattr(w.subprocess, "run", _hang)
    monkeypatch.setattr(w.ds, "load_settings", lambda: {"entity": "vacuum.zone_a"})
    monkeypatch.setattr(w.ds, "ha_get", lambda path, settings: {"attributes": {"schedule": None}})
    monkeypatch.setattr(w.ds, "tasks_from_attribute", lambda raw: [])
    raw, source = w.ContainerTransport().read_with_source()
    assert (raw, source) == ("", "ha")
    captured = capsys.readouterr()
    assert "may or may not" not in captured.err and "unknown" not in captured.err, captured.err


# 3. Direct Home Assistant calls: a timeout says the result is unknown and to check the robot before retrying.
HA_SETTINGS = {"entity": "vacuum.zone_a", "url": "http://127.0.0.1:8123", "token": "test-token"}


def _ha_timeout(path, payload):
    raise TimeoutError("timed out waiting for Home Assistant")


@pytest.mark.parametrize("call", [
    lambda: w.set_room_cleaning(HA_SETTINGS, 4, suction=1, cycles=1, post=_ha_timeout),
    lambda: w.select_map(HA_SETTINGS, 2, post=_ha_timeout),
    lambda: w.clean_segments(HA_SETTINGS, [4], post=_ha_timeout),
    lambda: w.robot_action(HA_SETTINGS, "dock", post=_ha_timeout),
], ids=["room_settings", "floor_switch", "start_clean", "robot_action"])
def test_a_home_assistant_timeout_says_the_result_is_unknown_and_to_check_the_robot(call):
    with pytest.raises(w.WriteRefused) as ex:
        call()
    shown = str(ex.value)
    assert "unknown" in shown, shown
    assert "check the robot" in shown.lower(), shown


# 4. Each direct Home Assistant call (room settings, floor switch, start clean, robot action) treats the same no-reply
# errors as set_cleaning_sequence does: a timeout, a lost connection, a URLError wrapping either, and a 502/503/504.
def _raiser(make_exc):
    def post(path, payload):
        raise make_exc()
    return post


def _http(code):
    return lambda: urllib.error.HTTPError("http://127.0.0.1:8123/", code, "reply", {}, io.BytesIO(b"{}"))


NO_REPLY_ERRORS = [
    ("timeout", lambda: TimeoutError("timed out")),
    ("connection_reset", lambda: ConnectionResetError("reset by peer")),
    ("urlerror_reset", lambda: urllib.error.URLError(reason=ConnectionResetError("reset by peer"))),
    ("urlerror_timeout", lambda: urllib.error.URLError(reason=TimeoutError("timed out"))),
    ("http_502", _http(502)),
    ("http_503", _http(503)),
    ("http_504", _http(504)),
    ("bad_status_line", lambda: http.client.BadStatusLine("garbage")),
    ("line_too_long", lambda: http.client.LineTooLong("header line")),
    ("ssl_eof", lambda: ssl.SSLEOFError("EOF occurred in violation of protocol")),
]
# Errors raised before any byte was sent: refused connection, name not found, certificate rejected.
UNSENT_ERRORS = [
    ("urlerror_refused", lambda: urllib.error.URLError(reason=ConnectionRefusedError("refused"))),
    ("urlerror_gaierror", lambda: urllib.error.URLError(reason=socket.gaierror("no such host"))),
    ("urlerror_cert", lambda: urllib.error.URLError(reason=ssl.SSLCertVerificationError("bad certificate"))),
    ("bare_refused", lambda: ConnectionRefusedError("refused")),
    ("bare_gaierror", lambda: socket.gaierror("no such host")),
    ("bare_cert", lambda: ssl.SSLCertVerificationError("bad certificate")),
    ("bare_invalid_url", lambda: http.client.InvalidURL("malformed configured URL")),
]
DIRECT_CALLS = {
    "room_settings": lambda post: w.set_room_cleaning(HA_SETTINGS, 4, suction=1, cycles=1, post=post),
    "floor_switch": lambda post: w.select_map(HA_SETTINGS, 2, post=post),
    "start_clean": lambda post: w.clean_segments(HA_SETTINGS, [4], post=post),
    "robot_action": lambda post: w.robot_action(HA_SETTINGS, "dock", post=post),
}


@pytest.mark.parametrize("name", sorted(DIRECT_CALLS))
@pytest.mark.parametrize("label,make_exc", NO_REPLY_ERRORS, ids=[e[0] for e in NO_REPLY_ERRORS])
def test_a_no_reply_error_from_a_direct_call_is_unknown_and_says_so_once(name, label, make_exc):
    with pytest.raises(w.WriteUnknown) as ex:
        DIRECT_CALLS[name](_raiser(make_exc))
    shown = str(ex.value)
    assert shown.count("unknown") == 1, shown
    assert "check the robot before" in shown.lower(), shown
    assert "nothing was" not in shown, shown


@pytest.mark.parametrize("name", sorted(DIRECT_CALLS))
@pytest.mark.parametrize("label,make_exc", UNSENT_ERRORS, ids=[e[0] for e in UNSENT_ERRORS])
def test_an_error_before_any_send_from_a_direct_call_is_a_refusal(name, label, make_exc):
    with pytest.raises(w.WriteRefused) as ex:
        DIRECT_CALLS[name](_raiser(make_exc))
    assert not isinstance(ex.value, w.WriteUnknown), str(ex.value)


@pytest.mark.parametrize("name", sorted(DIRECT_CALLS))
@pytest.mark.parametrize("code", [400, 401, 404])
def test_a_home_assistant_refusal_from_a_direct_call_stays_a_refusal(name, code):
    with pytest.raises(w.WriteRefused) as ex:
        DIRECT_CALLS[name](_raiser(_http(code)))
    assert not isinstance(ex.value, w.WriteUnknown), str(ex.value)
    assert "unknown" not in str(ex.value), str(ex.value)


@pytest.mark.parametrize("name", sorted(DIRECT_CALLS))
def test_a_timeout_message_says_unknown_once(name):
    with pytest.raises(w.WriteUnknown) as ex:
        DIRECT_CALLS[name](_raiser(lambda: TimeoutError("timed out")))
    assert str(ex.value).count("unknown") == 1, str(ex.value)
