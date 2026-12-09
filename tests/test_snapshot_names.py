"""Snapshot names: two writes in the same second must keep two files. The clock is frozen to one second; only the
microseconds move, so the names differ only if the snapshot name carries them. Transport and post are always faked."""
from datetime import datetime
from types import SimpleNamespace

import dreame_write as w

EXISTING = "5-1-13:00-1111111-1-1-0-0-1124208898,1124208907;12-1-14:00-1000000-1-1-0-0-1124143370"
NEW = "20-1-13:00-0100000-1-1-0-0-1124143369"
CFG = {"url": "http://ha.invalid", "token": "t", "entity": "vacuum.dora_l40"}


class FrozenClock(datetime):
    """Every call is the same wall-clock second; each call gets the next microsecond (distinct, deterministic)."""
    calls = 0

    @classmethod
    def now(cls, tz=None):
        FrozenClock.calls += 1
        return cls(2026, 12, 9, 10, 0, 0, FrozenClock.calls)


def freeze_one_second(monkeypatch):
    FrozenClock.calls = 0
    monkeypatch.setattr(w, "datetime", FrozenClock, raising=False)
    monkeypatch.setattr(w, "time", SimpleNamespace(strftime=lambda fmt, *a: FrozenClock.now().strftime(fmt)))


class FakeTransport:
    def __init__(self, after):
        self.after = after

    def send(self, value):
        pass

    def read(self):
        return self.after


def approve(tmp_path):
    f = tmp_path / "WRITE_APPROVED"
    f.write_text(NEW + "\n", encoding="utf-8")
    return f


def test_two_apply_task_writes_in_one_second_keep_two_snapshots(tmp_path, monkeypatch):
    freeze_one_second(monkeypatch)
    f = approve(tmp_path)
    snaps = tmp_path / "snaps"
    for _ in range(2):
        w.apply_task(NEW, EXISTING, FakeTransport(EXISTING + ";" + NEW), approval_file=f, snapshot_dir=snaps)
    assert len(list(snaps.glob("snapshot-*.txt"))) == 2


def test_two_apply_changes_writes_in_one_second_keep_two_snapshots(tmp_path, monkeypatch):
    freeze_one_second(monkeypatch)
    snaps = tmp_path / "snaps"
    for _ in range(2):
        w.apply_changes([NEW], [], EXISTING, FakeTransport(EXISTING + ";" + NEW), snapshot_dir=snaps)
    assert len(list(snaps.glob("snapshot-*.txt"))) == 2


def test_two_set_cleaning_sequence_writes_in_one_second_keep_two_undo_records(tmp_path, monkeypatch):
    freeze_one_second(monkeypatch)
    snaps = tmp_path / "snaps"
    for _ in range(2):
        w.set_cleaning_sequence(CFG, [3, 1], {"2": 1}, snapshot_dir=snaps, post=lambda p, b: 200)
    assert len(list(snaps.glob("order-*.json"))) == 2


def test_snapshot_names_still_sort_in_write_order(tmp_path, monkeypatch):
    freeze_one_second(monkeypatch)
    snaps = tmp_path / "snaps"
    for _ in range(3):
        w.set_cleaning_sequence(CFG, [3, 1], {}, snapshot_dir=snaps, post=lambda p, b: 200)
    names = sorted(p.name for p in snaps.glob("order-*.json"))
    assert names == [f"order-20261209-100000-00000{i}.json" for i in (1, 2, 3)], names
