"""atomic_io: a write either lands whole or leaves the old file, and never leaves a temp file behind."""
import os

import pytest

import atomic_io


def _leftovers(folder):
    return sorted(p.name for p in folder.iterdir() if p.name.endswith(".tmp"))


def test_content_is_written(tmp_path):
    target = tmp_path / "plan.json"
    atomic_io.atomic_write(target, '{"a": 1}\n')
    assert target.read_text(encoding="utf-8") == '{"a": 1}\n'


def test_bytes_are_written_unchanged(tmp_path):
    target = tmp_path / "map.png"
    atomic_io.atomic_write(target, b"\x89PNG\x00\xff")
    assert target.read_bytes() == b"\x89PNG\x00\xff"


def test_no_temp_file_is_left_after_success(tmp_path):
    target = tmp_path / "state.json"
    atomic_io.atomic_write(target, "first")
    atomic_io.atomic_write(target, "second")
    assert _leftovers(tmp_path) == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.json"]
    assert target.read_text(encoding="utf-8") == "second"


def test_two_permission_errors_then_the_write_still_succeeds(tmp_path, monkeypatch):
    real_replace = os.replace
    calls = []

    def locked_twice(src, dst):
        calls.append(src)
        if len(calls) <= 2:
            raise PermissionError(13, "file is locked by another process")
        return real_replace(src, dst)

    monkeypatch.setattr(atomic_io.os, "replace", locked_twice)
    target = tmp_path / "cache.json"
    atomic_io.atomic_write(target, "kept")
    assert len(calls) == 3
    assert target.read_text(encoding="utf-8") == "kept"
    assert _leftovers(tmp_path) == []


def test_temp_is_removed_after_a_permanent_failure(tmp_path, monkeypatch):
    target = tmp_path / "planner.json"
    target.write_text("old", encoding="utf-8")

    def always_locked(src, dst):
        raise PermissionError(13, "file is locked for good")

    monkeypatch.setattr(atomic_io.os, "replace", always_locked)
    monkeypatch.setattr(atomic_io.time, "sleep", lambda s: None)
    with pytest.raises(PermissionError):
        atomic_io.atomic_write(target, "new")
    assert _leftovers(tmp_path) == []
    assert target.read_text(encoding="utf-8") == "old"


def test_temp_name_keeps_the_target_name_as_prefix(tmp_path, monkeypatch):
    seen = []
    real_mkstemp = atomic_io.tempfile.mkstemp

    def spy(**kw):
        seen.append(kw)
        return real_mkstemp(**kw)

    monkeypatch.setattr(atomic_io.tempfile, "mkstemp", spy)
    atomic_io.atomic_write(tmp_path / "room.json", "x")
    assert seen == [{"dir": str(tmp_path), "prefix": "room.json.", "suffix": ".tmp"}]
