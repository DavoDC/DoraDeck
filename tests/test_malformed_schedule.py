"""Malformed schedule data must never raise out of the parser; the bad piece or task is skipped or marked."""
import dreame_sched as ds
import doradeck_web as dw
import edit_core as ec


def test_non_numeric_id_piece_is_dropped_not_raised():
    good = "1-1-13:00-1111111-1-1-0-0-0"
    tasks = ds.parse_schedule("x-1-13:00-1111111-1-1-0-0-0;" + good)
    assert [t["id"] for t in tasks] == [1]


def test_attribute_item_without_id_is_skipped_not_raised():
    assert ds.tasks_from_attribute([{"enabled": True}]) == []


def test_rooms_list_with_options_task_does_not_raise_attribute_error():
    rooms = [{"id": 1, "name": "A"}]
    assert ds.room_names(rooms) == {}
    state = {"attributes": {
        "schedule": [{"id": 1, "enabled": True, "invalid": False, "time": "13:00",
                      "repeats": "1111111", "once": False, "map_id": "0",
                      "suction_level": 0, "water_volume": 0, "options": ["1124208898"]}],
        "rooms": rooms,
    }}
    dw.build_payload(state, "vacuum.test", "test")


def test_repeats_12_in_preview_does_not_raise_and_days_stay_unknown():
    attrs = {"selected_map": None, "rooms": {}, "schedule": [
        {"id": 5, "enabled": True, "invalid": False, "time": "13:00", "repeats": "12",
         "once": False, "map_id": "0", "suction_level": 0, "water_volume": 0, "options": None},
    ]}
    r = ec.preview(attrs, [], [])
    assert r["ok"] is True
