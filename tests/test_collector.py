"""Background collector: floor stamps, events, per-run records, and their use by History."""
import json

import activity_merge as am
import collector as co


def st(state, floor="LowerMap", room=None, pos=None, bat=90, stamps=()):
    s = [{"entity_id": "vacuum.dora_l40", "state": state, "attributes": {"selected_map": floor, "battery_level": bat}},
         {"entity_id": "sensor.dora_l40_current_room", "state": "x", "attributes": {"room_name": room} if room else {}},
         {"entity_id": "camera.dora_l40_map", "state": "t", "attributes": {"vacuum_position": {"x": pos[0], "y": pos[1]}} if pos else {}}]
    for i, (name, at) in enumerate(stamps, 1):
        s.append({"entity_id": f"camera.dora_l40_map_{i}", "attributes": {"map_name": name, "updated_at": at}})
    return s


def test_a_run_is_recorded_with_floor_rooms_path_and_battery(tmp_path):
    c = co.Collector(tmp_path, "vacuum.dora_l40")
    assert c.step(st("docked"), 1000) is False
    assert c.step(st("cleaning", "UpperMap", "Zone L", (1, 2), 90), 1100) is True
    c.step(st("cleaning", "UpperMap", "Zone L", (1, 2), 89), 1110)  # same room and spot: nothing added
    c.step(st("cleaning", "UpperMap", "Zone P", (3, 4), 80), 1200)
    c.step(st("returning", "UpperMap", "Zone P", (5, 6), 70), 1300)
    assert c.step(st("docked", "UpperMap", None, None, 70), 1400) is False
    [rec] = co.load_runs(tmp_path)
    assert rec["floor"] == "UpperMap" and rec["rooms"] == ["Zone L", "Zone P"]
    assert [p[1:] for p in rec["path"]] == [[1, 2], [3, 4], [5, 6]]
    assert (rec["start"], rec["end"], rec["battery_start"], rec["battery_end"]) == (1100, 1400, 90, 70)
    events = [json.loads(x) for x in (tmp_path / "collect" / "events.jsonl").read_text().splitlines()]
    assert [e["state"] for e in events] == ["docked", "cleaning", "returning", "docked"]


def test_floor_stamps_are_kept_on_every_step(tmp_path):
    c = co.Collector(tmp_path, "vacuum.dora_l40")
    c.step(st("docked", stamps=[("UpperMap", "2026-12-15T16:23:42")]), 1)
    assert list(json.loads((tmp_path / "floor_stamps.json").read_text())) == ["UpperMap"]


def test_unreadable_replies_never_raise(tmp_path):
    c = co.Collector(tmp_path, "vacuum.dora_l40")
    for bad in (None, [], [None, "x"], [{"entity_id": "vacuum.dora_l40"}]):
        c.step(bad, 5)
    assert co.load_runs(tmp_path) == []


def test_a_short_unavailable_blip_does_not_end_the_run(tmp_path):
    c = co.Collector(tmp_path, "vacuum.dora_l40")
    c.step(st("cleaning", "UpperMap", "Zone L", (1, 2), 90), 1100)
    c.step(st("unavailable", "UpperMap", None, None, 90), 1200)
    assert c.run is not None  # the blip alone must not close the run
    c.step(st("cleaning", "UpperMap", "Zone P", (3, 4), 85), 1200 + am.BLIP_SECONDS - 1)
    c.step(st("docked", "UpperMap", None, None, 80), 1500)
    [rec] = co.load_runs(tmp_path)
    assert rec["rooms"] == ["Zone L", "Zone P"] and rec["end"] == 1500


def test_an_unavailable_outage_longer_than_the_blip_still_ends_the_run(tmp_path):
    c = co.Collector(tmp_path, "vacuum.dora_l40")
    c.step(st("cleaning", "UpperMap", "Zone L", (1, 2), 90), 1100)
    c.step(st("unavailable", "UpperMap", None, None, 90), 1200)
    c.step(st("unavailable", "UpperMap", None, None, 90), 1200 + am.BLIP_SECONDS)
    assert c.run is None
    [rec] = co.load_runs(tmp_path)
    assert rec["end"] == 1200 and rec["rooms"] == ["Zone L"]  # ends at the outage start, as before


def test_history_runs_take_floor_and_rooms_from_the_nearest_record():
    recs = [{"start": 1000, "floor": "UpperMap", "rooms": ["Zone L", "Zone P"]}, {"start": 90000, "floor": "LowerMap", "rooms": []}]
    runs = [{"timestamp": 1040}, {"timestamp": 90000}, {"timestamp": 50000}, {}]
    co.apply_records(runs, recs)
    assert (runs[0]["floor"], runs[0]["floor_guess"], runs[0]["rooms_seen"]) == ("Upper", False, ["Zone L", "Zone P"])
    assert runs[1]["floor"] == "Lower" and "rooms_seen" not in runs[1]
    assert "floor" not in runs[2] and "floor" not in runs[3]


def test_battery_falls_back_to_its_own_sensor():
    states = st("docked", bat=None) + [{"entity_id": "sensor.dora_l40_battery_level", "state": "88"}]
    assert co.observe(states, "vacuum.dora_l40")["battery"] == 88


def test_rooms_seen_lists_each_room_once_in_first_seen_order():
    recs = [{"start": 1000, "floor": "UpperMap", "rooms": ["Zone N", "Zone Q E", "Zone N", "Zone O", "Zone N", "Zone O", "Zone Q B"]}]
    runs = [{"timestamp": 1000}]
    co.apply_records(runs, recs)
    assert runs[0]["rooms_seen"] == ["Zone N", "Zone Q E", "Zone O", "Zone Q B"]
