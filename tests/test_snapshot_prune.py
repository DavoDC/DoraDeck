"""Snapshot pruning: each snapshot directory keeps only the newest KEEP_SNAPSHOTS files per pattern.

The clock is frozen (test_snapshot_names.freeze_one_second) so every name differs only by its microsecond
counter, which makes the sort order deterministic. Transport and post are always faked."""
import dreame_write as w
from test_snapshot_names import CFG, EXISTING, NEW, FakeTransport, freeze_one_second


def _names(snaps, pattern):
    return sorted(p.name for p in snaps.glob(pattern))


def test_snapshot_txt_keeps_only_the_newest_200(tmp_path, monkeypatch):
    freeze_one_second(monkeypatch)
    snaps = tmp_path / "snaps"
    for _ in range(205):
        w.apply_changes([NEW], [], EXISTING, FakeTransport(EXISTING + ";" + NEW), snapshot_dir=snaps)
    names = _names(snaps, "snapshot-*.txt")
    assert len(names) == w.KEEP_SNAPSHOTS == 200, len(names)
    assert names == [f"snapshot-20261209-100000-{i:06d}.txt" for i in range(6, 206)]


def test_order_json_keeps_only_the_newest_200(tmp_path, monkeypatch):
    freeze_one_second(monkeypatch)
    snaps = tmp_path / "snaps"
    for _ in range(205):
        w.set_cleaning_sequence(CFG, [3, 1], {"2": 1}, snapshot_dir=snaps, post=lambda p, b: 200)
    names = _names(snaps, "order-*.json")
    assert len(names) == 200, len(names)
    assert names == [f"order-20261209-100000-{i:06d}.json" for i in range(6, 206)]


def test_prune_keeps_newest_by_mtime_when_names_disagree(tmp_path):
    """After a DST fall-back the local-time names can sort against the real write order. Prune must go by mtime."""
    import os
    snaps = tmp_path / "snaps"
    snaps.mkdir()
    total = w.KEEP_SNAPSHOTS + 3
    base = 1_800_000_000  # a fixed epoch; file i gets mtime base - i, so higher i is OLDER by mtime
    for i in range(total):
        p = snaps / f"order-20261209-100000-{i:06d}.json"  # name order is the reverse of mtime order
        p.write_text("{}\n", encoding="utf-8")
        os.utime(p, (base - i, base - i))
    w._prune(snaps, "order-*.json")
    survivors = set(_names(snaps, "order-*.json"))
    newest = {f"order-20261209-100000-{i:06d}.json" for i in range(w.KEEP_SNAPSHOTS)}  # i = 0..199 are newest by mtime
    oldest = {f"order-20261209-100000-{i:06d}.json" for i in range(w.KEEP_SNAPSHOTS, total)}
    assert newest <= survivors, sorted(newest - survivors)
    assert not (oldest & survivors), sorted(oldest & survivors)
    assert len(survivors) == w.KEEP_SNAPSHOTS


def test_prune_skips_a_file_that_vanishes_before_stat(tmp_path, monkeypatch):
    """A file deleted between glob and stat must not raise out of the save path. The rest are pruned normally."""
    import os
    from pathlib import Path
    snaps = tmp_path / "snaps"
    snaps.mkdir()
    total = w.KEEP_SNAPSHOTS + 3
    base = 1_800_000_000  # file i gets mtime base - i, so higher i is OLDER by mtime
    for i in range(total):
        p = snaps / f"order-20261209-100000-{i:06d}.json"
        p.write_text("{}\n", encoding="utf-8")
        os.utime(p, (base - i, base - i))
    vanished = f"order-20261209-100000-{total - 1:06d}.json"  # the oldest file: stat() raises for it only
    real_stat = Path.stat

    def flaky_stat(self, *args, **kwargs):
        if self.name == vanished:
            raise FileNotFoundError(2, "No such file or directory", str(self))
        return real_stat(self, *args, **kwargs)
    monkeypatch.setattr(Path, "stat", flaky_stat)
    w._prune(snaps, "order-*.json")  # must not raise
    monkeypatch.setattr(Path, "stat", real_stat)
    survivors = set(_names(snaps, "order-*.json"))
    newest = {f"order-20261209-100000-{i:06d}.json" for i in range(w.KEEP_SNAPSHOTS)}
    pruned = {f"order-20261209-100000-{i:06d}.json" for i in range(w.KEEP_SNAPSHOTS, total - 1)}  # i = 200, 201
    assert newest <= survivors, sorted(newest - survivors)
    assert not (pruned & survivors), sorted(pruned & survivors)


def test_two_interleaved_reads_keep_their_own_source(monkeypatch):
    """A read that starts inside another read must not take the other read's label (the shared attribute did)."""
    import json
    import dreame_sched as ds
    monkeypatch.setattr(w.ContainerTransport, "ENABLED", True)
    monkeypatch.setattr(ds, "load_settings", lambda: {"entity": "vacuum.x"})
    monkeypatch.setattr(ds, "ha_get", lambda path, s: {"attributes": {"schedule": EXISTING}})
    t = w.ContainerTransport()
    calls = []
    inners = []

    def fake_run(self, mode, value=None):
        calls.append(mode)
        if len(calls) == 1:  # the outer read: a second read runs to completion inside it, then the outer one fails
            inners.append(t.read_with_source())
            raise RuntimeError("docker down")
        return json.dumps([{"value": NEW}])
    monkeypatch.setattr(w.ContainerTransport, "_run", fake_run)
    outer = t.read_with_source()
    inner = inners[0]
    assert inner == (NEW, "robot"), inner
    assert outer == (EXISTING, "ha"), outer
