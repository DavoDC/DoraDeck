"""A failure part way through deletes names only the tasks the container reports as deleted."""
import json
import subprocess

import pytest

import dreame_write as w
from test_dreame_write import EXISTING, NEW, FakeTransport2


def _run_with(monkeypatch, stdout, stderr="", code=1):
    monkeypatch.setattr(w.ContainerTransport, "ENABLED", True)

    def fake(cmd, **kw):
        if cmd[1] == "cp":
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, code, stdout, stderr)
    monkeypatch.setattr(w.subprocess, "run", fake)


def test_run_failure_carries_the_deleted_list(monkeypatch):
    _run_with(monkeypatch, json.dumps({"deleted": [5]}) + "\n", "Traceback boom")
    with pytest.raises(RuntimeError) as ex:
        w.ContainerTransport()._run("sync", "{}")
    assert ex.value.deleted == [5]


def test_run_failure_without_a_deleted_line_has_unknown_deleted(monkeypatch):
    _run_with(monkeypatch, "", "Traceback boom")
    with pytest.raises(RuntimeError) as ex:
        w.ContainerTransport()._run("sync", "{}")
    assert ex.value.deleted is None


class Failing(FakeTransport2):
    def __init__(self, deleted):
        super().__init__("")
        self._deleted = deleted

    def sync(self, delete_ids, value, expect=None):
        err = RuntimeError("robot script exit 1: boom")
        err.deleted = self._deleted
        raise err


TWO = EXISTING + ";30-1-09:00-1000000-1-1-0-0-1124143371"


def test_message_names_only_the_deleted_ids_when_known(tmp_path):
    with pytest.raises(w.WriteRefused) as ex:
        w.apply_changes([NEW], [5, 12], TWO, Failing([5]), snapshot_dir=tmp_path, delete_mode="action")
    shown = str(ex.value)
    assert "task 5" in shown and "12" not in shown and "may already" not in shown
    assert "Reload" in shown


def test_message_says_may_and_names_all_when_the_list_is_unknown(tmp_path):
    with pytest.raises(w.WriteRefused) as ex:
        w.apply_changes([NEW], [5, 12], TWO, Failing(None), snapshot_dir=tmp_path, delete_mode="action")
    shown = str(ex.value)
    assert "may already be deleted" in shown and "5, 12" in shown


def test_nothing_deleted_is_not_reported_as_deleted(tmp_path):
    with pytest.raises(w.WriteRefused) as ex:
        w.apply_changes([NEW], [5, 12], TWO, Failing([]), snapshot_dir=tmp_path, delete_mode="action")
    assert "deleted from Dora" not in str(ex.value)
