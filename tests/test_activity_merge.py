"""Merging HA states with cleaning-history runs, the true dock time, and per-day schedule snapshots (synthetic data)."""
from datetime import datetime

import activity_merge as am
import probe
import schedule_snapshots as ss

Z = "+00:00"


def ts(h, m=0, day=14):
    return datetime.fromisoformat(f"2026-12-{day:02d}T{h:02d}:{m:02d}:00{Z}").timestamp()


def iso(h, m=0, day=14):
    return f"2026-12-{day:02d}T{h:02d}:{m:02d}:00{Z}"


def view(rows):
    return probe.activity_view([rows], iso(23, 0))


def hist(*runs):
    return {"attributes": {f"r{i}": {"timestamp": s, "cleaning_time": f"{mins} min", **({"multiple_cleaning_time": e} if e else {})}
                           for i, (s, mins, e) in enumerate(runs)}}


def test_run_intervals_use_end_stamp_else_minutes():
    iv = am.run_intervals(hist((ts(13), 27, ts(13, 29)), (ts(14), 45, None), (ts(15), 0, None)))
    assert iv == [(ts(13), ts(13, 29)), (ts(14), ts(14) + 45 * 60)]


def test_history_run_overrides_a_docked_only_entity():
    v = view([{"state": "docked", "last_changed": iso(0)}])
    m = am.merge_activity(v, am.run_intervals(hist((ts(13), 27, ts(13, 29)), (ts(14), 45, ts(14, 47)))), iso(0), iso(23))
    assert [(g["state"], g.get("src")) for g in m["segments"]] == [
        ("docked", None), ("cleaning", "history"), ("docked", None), ("cleaning", "history"), ("docked", None)]
    assert m["events"][0]["state"] == "docked" and m["events"][1]["state"] == "cleaning"


def test_ha_cleaning_state_wins_over_history():
    v = view([{"state": "docked", "last_changed": iso(0)}, {"state": "cleaning", "last_changed": iso(13)}, {"state": "docked", "last_changed": iso(14)}])
    m = am.merge_activity(v, [(ts(13, 5), ts(13, 50))], iso(0), iso(23))
    assert [g.get("src") for g in m["segments"]] == [None, None, None]


def test_unavailable_blip_is_folded_and_long_outage_kept():
    v = view([{"state": "docked", "last_changed": iso(0)}, {"state": "unavailable", "last_changed": iso(5)},
              {"state": "docked", "last_changed": iso(5, 0).replace(":00+", ":04+")}, {"state": "unavailable", "last_changed": iso(8)},
              {"state": "docked", "last_changed": iso(9)}])
    m = am.merge_activity(v, [], iso(0), iso(23))
    assert [g["state"] for g in m["segments"]] == ["docked", "unavailable", "docked"]


def test_dock_since_is_end_of_last_run_not_last_changed():
    v = view([{"state": "docked", "last_changed": iso(0)}])
    m = am.merge_activity(v, [(ts(14), ts(14, 47))], iso(0), iso(23))
    assert m["dock_since"] == am._iso(ts(14, 47))


def test_dock_since_uses_run_older_than_the_window_and_none_when_active():
    v = view([{"state": "docked", "last_changed": iso(10)}])
    assert am.merge_activity(v, [(ts(2), ts(3))], iso(10), iso(23))["dock_since"] == am._iso(ts(3))
    busy = view([{"state": "docked", "last_changed": iso(0)}, {"state": "cleaning", "last_changed": iso(20)}])
    assert am.merge_activity(busy, [], iso(0), iso(23))["dock_since"] is None
    assert am.merge_activity(view([{"state": "docked", "last_changed": iso(0)}]), [], iso(0), iso(23))["dock_since"] is None


def test_run_in_a_gap_with_no_ha_rows_is_painted():
    m = am.merge_activity({"segments": []}, [(ts(13), ts(14))], iso(0), iso(23))
    assert [(g["state"], g["src"]) for g in m["segments"]] == [("cleaning", "history")]


TASKS = [{"id": 1, "enabled": True, "invalid": False, "time": "13:00", "days": ["Mon", "Tue"], "global": False, "map_id": 1,
          "rooms": [{"id": 3, "name": "Room A"}, {"id": 4, "name": "Room B"}]},
         {"id": 2, "enabled": True, "invalid": False, "time": "14:00", "days": ["Mon"], "global": False, "map_id": 1, "rooms": [{"id": 5, "name": "Room C"}]},
         {"id": 3, "enabled": False, "invalid": False, "time": "15:00", "days": ["Mon"], "global": False, "map_id": 1, "rooms": [{"id": 9, "name": "X"}]}]


def local(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi).timestamp()


def test_snapshot_records_only_changes(tmp_path):
    assert ss.record(tmp_path, TASKS, datetime(2026, 12, 14, 9, 0).astimezone())
    assert not ss.record(tmp_path, TASKS)
    assert not ss.record(tmp_path, [])
    changed = [dict(TASKS[0], rooms=[{"id": 3, "name": "Room A"}])] + TASKS[1:]
    assert ss.record(tmp_path, changed)
    assert len(ss.load(tmp_path)) == 2


def test_guess_matches_weekday_and_time_within_tolerance(tmp_path):
    ss.record(tmp_path, TASKS, datetime(2026, 12, 14, 9, 0).astimezone())
    v = ss.load(tmp_path)
    g = ss.guess_rooms(v, local(2026, 12, 14, 14, 0))  # Monday
    assert g["rooms"] == [{"id": 5, "name": "Room C"}] and g["basis"] == "snapshot"
    assert ss.guess_rooms(v, local(2026, 12, 14, 13, 1))["rooms"][0]["id"] == 3
    assert ss.guess_rooms(v, local(2026, 12, 15, 14, 0)) is None  # Tuesday has no 14:00 task
    assert ss.guess_rooms(v, local(2026, 12, 14, 11, 1)) is None  # off schedule
    assert ss.guess_rooms(v, local(2026, 12, 14, 15, 0)) is None  # disabled task ignored
    assert ss.guess_rooms(v, local(2026, 12, 7, 14, 0))["basis"] == "later"  # before the first snapshot: best effort


def test_guess_uses_the_version_in_force_that_day(tmp_path):
    ss.record(tmp_path, TASKS, datetime(2026, 12, 14, 9, 0).astimezone())
    ss.record(tmp_path, [dict(TASKS[1], rooms=[{"id": 8, "name": "Room D"}])], datetime(2026, 12, 20, 9, 0).astimezone())
    v = ss.load(tmp_path)
    assert ss.guess_rooms(v, local(2026, 12, 14, 14, 0))["rooms"][0]["id"] == 5
    assert ss.guess_rooms(v, local(2026, 12, 21, 14, 0))["rooms"][0]["id"] == 8


def test_bad_snapshot_file_is_empty(tmp_path):
    (tmp_path / ss.FILE).write_text("{not json", encoding="utf-8")
    assert ss.load(tmp_path) == [] and ss.guess_rooms([], 0) is None
