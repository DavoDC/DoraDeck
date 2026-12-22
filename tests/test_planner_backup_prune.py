"""Pruning must never delete the backup that was just made.

shutil.copy2 keeps the source file's mtime, so a planner.json restored by hand
from an old file gives a new backup an old mtime. The backup just made is never
pruned, and the others go oldest mtime first (name breaks ties), so recent real saves survive even when
30 hand-named or clock-skewed files sort after them.
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import planner as pl  # noqa: E402

OLD_EPOCH = 946684800  # 2000-01-01 UTC, far older than any real backup


def _seed_backups(bk, count):
    bk.mkdir(parents=True, exist_ok=True)
    names = []
    for i in range(count):
        name = f"planner-2010{1 + i // 28:02d}{1 + i % 28:02d}-000000-000000.json"
        f = bk / name
        f.write_text("{}\n", encoding="utf-8")
        os.utime(f, (OLD_EPOCH + 3600 * (i + 1), OLD_EPOCH + 3600 * (i + 1)))
        names.append(name)
    return names


def test_new_backup_survives_when_source_has_very_old_mtime(tmp_path):
    p = tmp_path / "planner.json"
    p.write_text('{"room_settings": {}, "cleans_per_week": {}}\n', encoding="utf-8")
    os.utime(p, (OLD_EPOCH, OLD_EPOCH))  # hand-restored old file keeps its old mtime
    bk = tmp_path / "backups"
    originals = set(_seed_backups(bk, pl.PLANNER_BACKUPS_KEEP))

    pl.set_room_setting("Room A", 2, 1, path=p, backup_dir=bk)

    kept = sorted(f.name for f in bk.glob("planner-*.json"))
    assert len(kept) == pl.PLANNER_BACKUPS_KEEP
    new = [n for n in kept if n not in originals]
    assert len(new) == 1, f"the backup just made was pruned; kept={kept}"
    assert new[0] == max(kept), "the newest backup by name must survive"


def test_prune_drops_the_oldest_files_first(tmp_path):
    # mtimes follow name order here (as _seed_backups writes them), so the oldest name is also the oldest mtime
    bk = tmp_path / "backups"
    names = _seed_backups(bk, pl.PLANNER_BACKUPS_KEEP + 2)

    pl._prune_backups(bk)

    kept = {f.name for f in bk.glob("planner-*.json")}
    assert len(kept) == pl.PLANNER_BACKUPS_KEEP
    assert max(names) in kept
    assert all(n not in kept for n in sorted(names)[:2])


def test_recent_real_saves_survive_when_30_older_mtime_files_sort_after_them(tmp_path):
    """Hand-named or clock-skewed backups with old mtimes sort AFTER the real ones. Each real save must
    prune by age, so the three recent real backups all survive, and the folder holds at most PLANNER_BACKUPS_KEEP."""
    p = tmp_path / "planner.json"
    p.write_text('{"room_settings": {}, "cleans_per_week": {}}\n', encoding="utf-8")
    bk = tmp_path / "backups"
    bk.mkdir()
    later = [f"planner-2030{1 + i // 28:02d}{1 + i % 28:02d}-000000-000000.json" for i in range(pl.PLANNER_BACKUPS_KEEP)]
    for i, name in enumerate(later):
        f = bk / name
        f.write_text("{}\n", encoding="utf-8")
        os.utime(f, (OLD_EPOCH + 3600 * (i + 1), OLD_EPOCH + 3600 * (i + 1)))

    real = []
    for _ in range(3):
        before = {f.name for f in bk.glob("planner-*.json")}
        pl.set_room_setting("Room A", 2, 1, path=p, backup_dir=bk)
        real += [n for n in {f.name for f in bk.glob("planner-*.json")} - before]

    kept = {f.name for f in bk.glob("planner-*.json")}
    assert len(real) == 3, real
    missing = [n for n in real if n not in kept]
    assert not missing, f"recent real backups were pruned: {missing}; kept={sorted(kept)}"
    assert len(kept) <= pl.PLANNER_BACKUPS_KEEP


def test_backup_just_written_survives_when_30_others_sort_after_it(tmp_path):
    """A hand-named file or a clock set back can put 30 older-looking names after the backup just made.
    That backup must survive, and the folder still holds at most PLANNER_BACKUPS_KEEP files."""
    p = tmp_path / "planner.json"
    p.write_text('{"room_settings": {}, "cleans_per_week": {}}\n', encoding="utf-8")
    bk = tmp_path / "backups"
    bk.mkdir()
    later = [f"planner-2030{1 + i // 28:02d}{1 + i % 28:02d}-000000-000000.json" for i in range(pl.PLANNER_BACKUPS_KEEP - 1)]
    for name in later + ["planner-keep-00.json"]:
        (bk / name).write_text("{}\n", encoding="utf-8")

    pl.set_room_setting("Room A", 2, 1, path=p, backup_dir=bk)

    kept = sorted(f.name for f in bk.glob("planner-*.json"))
    assert len(kept) <= pl.PLANNER_BACKUPS_KEEP, kept
    new = [n for n in kept if n not in later and n != "planner-keep-00.json"]
    assert len(new) == 1, f"the backup just made was pruned; kept={kept}"


def test_set_weekly_keeps_the_backup_it_just_made_when_the_folder_is_full_of_later_names(tmp_path):
    """Same guard through the weekly-clean path: set_weekly must protect the backup it just wrote."""
    p = tmp_path / "planner.json"
    p.write_text('{"room_settings": {}, "cleans_per_week": {}}\n', encoding="utf-8")
    bk = tmp_path / "backups"
    bk.mkdir()
    later = [f"planner-2030{1 + i // 28:02d}{1 + i % 28:02d}-000000-000000.json" for i in range(pl.PLANNER_BACKUPS_KEEP)]
    for name in later:
        (bk / name).write_text("{}\n", encoding="utf-8")

    pl.set_weekly("Room A", 2, path=p, backup_dir=bk)

    kept = sorted(f.name for f in bk.glob("planner-*.json"))
    assert len(kept) == pl.PLANNER_BACKUPS_KEEP, kept
    new = [n for n in kept if n not in later]
    assert len(new) == 1, f"the backup set_weekly just made was pruned; kept={kept}"
