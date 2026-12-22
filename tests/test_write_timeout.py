"""A robot write that times out says the result is unknown, and the container script never reaches an error.

Every transport here is faked: subprocess.run is replaced, and no docker, Home Assistant or robot is called.
"""
import subprocess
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
