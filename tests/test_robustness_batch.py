"""Robustness batch: one red test per fix (atomic_io, probe cache, dreame plan import, planner backups, edit order, launcher)."""
import importlib.util
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

import atomic_io
import edit_core as ec
import launcher
import planner
import probe

REPO = Path(__file__).resolve().parent.parent
EXAMPLE_PLAN = REPO / "config" / "plan.example.json"


# (a) atomic_io: a non-text, non-bytes value is refused, and the wait budget is about 2 s

def test_non_bytes_data_is_refused_not_written_as_zero_bytes(tmp_path):
    target = tmp_path / "plan.json"
    try:
        atomic_io.atomic_write(target, 5)
    except TypeError:
        pass
    else:
        raise AssertionError("atomic_write(5) did not raise TypeError")
    assert sorted(p.name for p in tmp_path.iterdir()) == []


def test_replace_retries_about_two_seconds_in_total_with_backoff(tmp_path, monkeypatch):
    real_replace = os.replace
    waits, calls = [], []

    def locked_six_times(src, dst):
        calls.append(src)
        if len(calls) <= 6:
            raise PermissionError(13, "file is locked by another process")
        return real_replace(src, dst)

    monkeypatch.setattr(atomic_io.os, "replace", locked_six_times)
    monkeypatch.setattr(atomic_io.time, "sleep", waits.append)
    target = tmp_path / "s.json"
    atomic_io.atomic_write(target, "ok")
    assert target.read_text(encoding="utf-8") == "ok"
    assert 1.5 <= sum(waits) <= 2.5, waits
    assert waits == sorted(waits)


# (b) probe: the state cache goes through atomic_io, not a fixed state.json.tmp name

def test_state_cache_is_written_through_atomic_write(tmp_path, monkeypatch):
    seen = []
    real = atomic_io.atomic_write

    def spy(path, data):
        seen.append(Path(path).name)
        return real(path, data)

    monkeypatch.setattr(atomic_io, "atomic_write", spy)
    probe.write_cache(tmp_path, {"a": 1}, datetime(2026, 12, 9, 12, 0))
    assert seen == ["state.json"]
    assert not (tmp_path / "state.json.tmp").exists()


# (c) dreame_sched: a broken config/plan.json must not break import

def test_broken_plan_json_falls_back_to_the_example_at_import(tmp_path, capsys):
    src_dir = tmp_path / "src"
    cfg_dir = tmp_path / "config"
    src_dir.mkdir()
    cfg_dir.mkdir()
    shutil.copy(REPO / "src" / "dreame_sched.py", src_dir / "dreame_sched.py")
    shutil.copy(EXAMPLE_PLAN, cfg_dir / "plan.example.json")
    (cfg_dir / "plan.json").write_text("{not json", encoding="utf-8")
    spec = importlib.util.spec_from_file_location("dreame_sched_copy", src_dir / "dreame_sched.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    import dreame_sched as ds
    base, extras = ds.load_plan(EXAMPLE_PLAN)
    assert mod.BASE_ROOMS == base
    assert mod.WEEK_EXTRAS == extras
    err_lines = [line for line in capsys.readouterr().err.splitlines() if line.strip()]
    assert len(err_lines) == 1, err_lines


# (d) planner: two backups in the same second must not overwrite each other

def test_two_backups_in_the_same_second_do_not_overwrite(tmp_path, monkeypatch):
    class SameSecond:  # the clock stays on one second; only the microseconds move on
        ticks = iter(range(1, 1000))

        @classmethod
        def now(cls):
            return datetime(2026, 1, 1, 0, 0, 0, next(cls.ticks))

    p = tmp_path / "planner.json"
    shutil.copy(planner.EXAMPLE_FILE, p)
    backups = tmp_path / "bk"
    monkeypatch.setattr(planner, "datetime", SameSecond)
    planner.set_room_setting("Zone N E", 2, 1, path=p, backup_dir=backups)
    planner.set_room_setting("Zone N E", 3, 2, path=p, backup_dir=backups)
    assert len(list(backups.glob("planner-*.json"))) == 2


# (e) edit_core: a superscript digit is not a cleaning order and must not raise

def test_order_with_a_superscript_digit_is_unnumbered_not_a_crash():
    assert ec.sequence_after({1: "²", 2: "1", 3: "2"}, 4, 1) == [4, 2, 3]


# (g) launcher: an old instance still holding the port is a failed launch, not a success

def test_launch_fails_when_the_old_instance_still_holds_the_port(tmp_path):
    ok = tmp_path / "config.json"
    ok.write_text("{}")
    logged = []
    rc = launcher.launch(8478, config_path=ok, owner_of=lambda p: 55,
                         info_of=lambda p: {"repo": "DoraDeck", "sha": "abc"}, kill=lambda pid: None,
                         spawn=lambda cmd, flags: None, open_url=lambda u: None, sleep=lambda s: None,
                         log=logged.append, message_box=lambda t: None)
    assert rc == 1
    assert not any("launched" in m for m in logged), logged
