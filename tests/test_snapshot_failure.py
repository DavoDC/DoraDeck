"""A failed safety-snapshot write must refuse the change cleanly: WriteRefused, and nothing sent to the robot. The transport is always faked."""
from pathlib import Path

import pytest

import dreame_write as w

EXISTING = "5-1-13:00-1111111-1-1-0-0-1124208898,1124208907;12-1-14:00-1000000-1-1-0-0-1124143370"
NEW = "20-1-13:00-0100000-1-1-0-0-1124143369"


class _Recorder:
    """Fake transport that records every write, so a test can assert zero sends."""

    def __init__(self):
        self.sends = []

    def send(self, value):
        self.sends.append(value)

    def sync(self, ids, value):
        self.sends.append(("sync", value))

    def delete(self, task_id):
        self.sends.append(("delete", task_id))

    def read(self):
        return EXISTING


def _snapshot_write_fails(monkeypatch):
    real = Path.write_text

    def boom(self, *a, **k):
        if self.name.startswith("snapshot-"):
            raise OSError(28, "No space left on device")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "write_text", boom)


def test_apply_changes_snapshot_oserror_refuses_and_sends_nothing(tmp_path, monkeypatch):
    _snapshot_write_fails(monkeypatch)
    t = _Recorder()
    with pytest.raises(w.WriteRefused, match="Could not save the safety snapshot, nothing was sent to the robot"):
        w.apply_changes([NEW], [], EXISTING, t, snapshot_dir=tmp_path)
    assert t.sends == [], f"nothing may reach the robot, got {t.sends}"
