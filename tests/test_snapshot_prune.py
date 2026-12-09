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
