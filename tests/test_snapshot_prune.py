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


def test_two_interleaved_reads_keep_their_own_source(monkeypatch):
    """A read that starts inside another read must not take the other read's label (the shared attribute did)."""
    import json
    import dreame_sched as ds
    monkeypatch.setattr(w.ContainerTransport, "ENABLED", True)
    monkeypatch.setattr(ds, "load_settings", lambda: {"entity": "vacuum.x"})
    monkeypatch.setattr(ds, "ha_get", lambda path, s: {"attributes": {"schedule": EXISTING}})
    t = w.ContainerTransport()
    calls = []

    def fake_run(self, mode, value=None):
        calls.append(mode)
        if len(calls) == 1:  # the outer read: a second read runs to completion inside it, then the outer one fails
            inner = t.read_with_source()
            calls.append(inner)
            raise RuntimeError("docker down")
        return json.dumps([{"value": NEW}])
    monkeypatch.setattr(w.ContainerTransport, "_run", fake_run)
    outer = t.read_with_source()
    inner = calls[1]
    assert inner == (NEW, "robot"), inner
    assert outer == (EXISTING, "ha"), outer
