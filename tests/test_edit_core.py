import copy
from pathlib import Path

import pytest

import edit_core as ec

ATTRS = {
    "selected_map_id": 1,
    "rooms": {"M": [{"id": 2, "name": "Zone A"}, {"id": 11, "name": "Zone D"},
                    {"id": 9, "name": "Zone B"}, {"id": 10, "name": "Zone C"}]},
    "schedule": [
        {"id": 5, "enabled": True, "invalid": False, "time": "13:00", "repeats": "1111111", "once": False,
         "map_id": "1", "suction_level": 0, "water_volume": 0, "options": ["1124208898", "1124208907"]},
        {"id": 11, "enabled": True, "invalid": False, "time": "14:00", "repeats": "0100000", "once": False,
         "map_id": "0", "suction_level": 0, "water_volume": 297795604, "options": None},
    ],
}


def test_rooms_list_has_ids_and_names():
    assert ec.rooms_list(ATTRS)[0] == {"id": 2, "name": "Zone A"}
    assert len(ec.rooms_list(ATTRS)) == 4


TWO_MAPS = {
    "selected_map": "MapB",
    "rooms": {"MapA": [{"id": 2, "name": "Zone A"}, {"id": 3, "name": "Zone B"}],
              "MapB": [{"id": 2, "name": "Zone C"}, {"id": 3, "name": "Zone D"}]},
    "schedule": [],
}


def test_rooms_list_returns_only_the_selected_map_rooms_once_each():
    out = ec.rooms_list(TWO_MAPS)
    assert out == [{"id": 2, "name": "Zone C"}, {"id": 3, "name": "Zone D"}]


def test_rooms_list_without_selected_map_dedupes_by_id_keeping_first():
    attrs = copy.deepcopy(TWO_MAPS)
    del attrs["selected_map"]
    assert ec.rooms_list(attrs) == [{"id": 2, "name": "Zone A"}, {"id": 3, "name": "Zone B"}]


def test_rooms_list_unknown_selected_map_falls_back_deduped():
    attrs = copy.deepcopy(TWO_MAPS)
    attrs["selected_map"] = "MapZ"
    assert ec.rooms_list(attrs) == [{"id": 2, "name": "Zone A"}, {"id": 3, "name": "Zone B"}]


def test_plan_edit_by_name_resolves_ids_from_selected_map_only():
    r = ec.plan_edit(TWO_MAPS, week=(_every_day(["Zone D"]), {}), settings={})
    assert r["missing"] == []
    assert r["adds"][0]["rooms"] == [3]
    r = ec.plan_edit(TWO_MAPS, week=(_every_day(["Zone A"]), {}), settings={})
    assert r["missing"] == ["Zone A"]


def _every_day(rooms):
    return {d: list(rooms) for d in ec.DISPLAY_DAYS}


def test_plan_edit_makes_one_1300_task_per_distinct_early_room_set():
    early = {d: ["Zone D"] for d in ("Mon", "Tue", "Wed", "Thu")}
    early.update({d: ["Zone B"] for d in ("Fri", "Sat", "Sun")})
    r = ec.plan_edit(ATTRS, week=(early, {"Wed": ["Zone C"]}), settings={})
    early_adds = [a for a in r["adds"] if a["time"] == ec.ds.PLAN_TIME]
    assert [a["days"] for a in early_adds] == [["Mon", "Tue", "Wed", "Thu"], ["Fri", "Sat", "Sun"]]
    assert [a["rooms"] for a in early_adds] == [[11], [9]]
    extra = [a for a in r["adds"] if a["time"] == ec.ds.EXTRA_TIME]
    assert [(a["days"], a["rooms"]) for a in extra] == [(["Wed"], [10])]
    assert "error" not in r


def _hand_made_tasks(n):
    return [dict(HAND_MADE, id=100 + i) for i in range(n)]


def test_a_plan_that_would_hold_more_than_ten_tasks_is_refused_with_the_count():
    attrs = copy.deepcopy(ATTRS)
    attrs["schedule"] = attrs["schedule"] + _hand_made_tasks(9)   # 9 kept tasks the plan does not know
    early = {d: ["Zone D"] for d in ("Mon", "Tue", "Wed", "Thu")}
    early.update({d: ["Zone B"] for d in ("Fri", "Sat", "Sun")})
    r = ec.plan_edit(attrs, week=(early, {"Wed": ["Zone C"]}), settings={})
    assert r["adds"] == [] and r["deletes"] == [] and r["missing"] == []
    assert "12" in r["error"] and str(ec.MAX_TASKS) in r["error"]


def test_exactly_the_robot_limit_is_allowed():
    attrs = copy.deepcopy(ATTRS)
    attrs["schedule"] = attrs["schedule"] + _hand_made_tasks(7)   # 3 planned + 7 kept = 10
    early = {d: ["Zone D"] for d in ("Mon", "Tue", "Wed", "Thu")}
    early.update({d: ["Zone B"] for d in ("Fri", "Sat", "Sun")})
    r = ec.plan_edit(attrs, week=(early, {"Wed": ["Zone C"]}), settings={})
    assert "error" not in r


def test_next_ids_skips_used_and_counts_up():
    assert ec.next_ids(ATTRS, 2) == [12, 13]


def test_build_refuses_when_the_current_floor_is_unknown_never_map_1():
    names = {r["id"]: r["name"] for r in ec.rooms_list(ATTRS)}
    draft = {"days": ["Mon"], "time": "13:00", "rooms": [2]}
    for missing in ({}, {"selected_map_id": None}):
        attrs = copy.deepcopy(ATTRS)
        attrs.pop("selected_map_id")
        attrs.update(missing)
        built, err = ec._build(attrs, names, 12, draft, "new task")
        assert built is None
        assert err.startswith("new task 12:") and "current floor is unknown" in err
        r = ec.preview(attrs, [draft], [])
        assert r["ok"] is False and r["new_tasks"] == []
        assert "current floor is unknown" in r["errors"][0]
        r = ec.preview(attrs, [], [], edits=[{"id": 5, "days": ["Mon"], "time": "13:00", "rooms": [2]}])
        assert r["ok"] is False and r["edits"] == []
        assert "current floor is unknown" in r["errors"][0]


def test_delete_row_room_names_follow_selected_map():
    attrs = copy.deepcopy(ATTRS)
    attrs["selected_map"] = "MapA"
    attrs["rooms"] = {"MapA": [{"id": 2, "name": "Zone B"}, {"id": 11, "name": "Zone D"}],
                      "MapB": [{"id": 2, "name": "Room 2"}, {"id": 11, "name": "Room 11"}]}
    r = ec.preview(attrs, [], [5])
    assert r["deletes"][0]["room_names"] == ["Zone B", "Zone D"]


def test_preview_builds_strings_and_names():
    r = ec.preview(ATTRS, [{"days": ["Mon"], "time": "13:00", "rooms": [2, 11, 9]}], [11])
    assert r["ok"] is True
    t = r["new_tasks"][0]
    assert t["id"] == 12 and t["string"].startswith("12-1-13:00-0100000-1-1-0-0-")
    assert t["room_names"] == ["Zone A", "Zone D", "Zone B"]
    assert r["deletes"][0]["id"] == 11 and r["deletes"][0]["global"] is True


def test_preview_edit_keeps_id_suction_and_state():
    r = ec.preview(ATTRS, [], [], edits=[{"id": 5, "days": ["Mon", "Thu"], "time": "13:30", "rooms": [2, 9]}])
    assert r["ok"] is True and r["new_tasks"] == []
    e = r["edits"][0]
    assert e["id"] == 5 and e["string"].startswith("5-1-13:30-0100100-1-1-0-0-")
    assert e["room_names"] == ["Zone A", "Zone B"]


def test_preview_edit_rejects_unknown_id_and_bad_rooms():
    assert ec.preview(ATTRS, [], [], edits=[{"id": 99, "days": ["Mon"], "time": "13:00", "rooms": [2]}])["ok"] is False
    assert ec.preview(ATTRS, [], [], edits=[{"id": 5, "days": ["Mon"], "time": "13:00", "rooms": [99]}])["ok"] is False


def test_preview_cannot_edit_and_delete_the_same_task():
    r = ec.preview(ATTRS, [], [5], edits=[{"id": 5, "days": ["Mon"], "time": "13:00", "rooms": [2]}])
    assert r["ok"] is False


def test_preview_edit_counts_toward_day_coverage():
    r = ec.preview(ATTRS, [], [], edits=[{"id": 5, "days": ["Mon"], "time": "13:00", "rooms": [2]}])
    assert "Tue would have no tasks" in r["warnings"] or any("Tue" in w for w in r["warnings"])


def test_preview_rejects_unknown_room_and_unknown_delete():
    assert ec.preview(ATTRS, [{"days": ["Mon"], "time": "13:00", "rooms": [99]}], [])["ok"] is False
    assert ec.preview(ATTRS, [], [777])["ok"] is False


def test_preview_rejects_bad_time_empty_rooms_or_days():
    for add in ({"days": ["Mon"], "time": "9am", "rooms": [2]},
                {"days": ["Mon"], "time": "13:00", "rooms": []},
                {"days": [], "time": "13:00", "rooms": [2]},
                {"days": ["Mon"], "time": "13:00", "rooms": [2, 2]}):
        assert ec.preview(ATTRS, [add], [])["ok"] is False


def test_preview_warns_when_a_day_is_left_empty():
    r = ec.preview(ATTRS, [], [5, 11])
    assert r["ok"] is True
    assert any("no tasks" in w for w in r["warnings"])


def test_preview_changes_nothing_in_the_input():
    import copy
    before = copy.deepcopy(ATTRS)
    ec.preview(ATTRS, [{"days": ["Mon"], "time": "13:00", "rooms": [2]}], [11])
    assert ATTRS == before


def test_plan_edit_adds_week_and_deletes_every_existing_task():
    attrs = dict(ATTRS)
    names = list(dict.fromkeys(ec.ds.BASE_ROOMS + [n for ex in ec.ds.WEEK_EXTRAS.values() for n in ex]))
    attrs["rooms"] = {"M": [{"id": i + 2, "name": n} for i, n in enumerate(names)]}
    e = ec.plan_edit(attrs)
    assert sorted(e["deletes"]) == [5, 11]
    assert e["adds"][0]["days"] == list(ec.DISPLAY_DAYS) and e["adds"][0]["time"] == ec.ds.PLAN_TIME
    assert len(e["adds"]) <= 8 and all(a["time"] == ec.ds.EXTRA_TIME and len(a["days"]) == 1 for a in e["adds"][1:])
    assert all(set(a["rooms"]).isdisjoint(e["adds"][0]["rooms"]) for a in e["adds"][1:])


def test_plan_edit_reports_missing_rooms():
    e = ec.plan_edit(ATTRS)
    assert e["adds"] == [] and e["missing"]


def _off_attrs():
    a = copy.deepcopy(ATTRS)
    a["schedule"][0]["enabled"] = False
    return a


def test_editing_an_off_task_keeps_it_off():
    r = ec.preview(_off_attrs(), [], [], edits=[{"id": 5, "days": ["Mon"], "time": "13:00", "rooms": [2]}])
    assert r["ok"] and r["edits"][0]["string"].split("-")[1] == "0" and r["edits"][0]["enabled"] is False


def test_an_edit_can_switch_a_task_on_or_off():
    on = ec.preview(_off_attrs(), [], [], edits=[{"id": 5, "days": ["Mon"], "time": "13:00", "rooms": [2], "enabled": True}])
    assert on["edits"][0]["string"].split("-")[1] == "1"
    off = ec.preview(ATTRS, [], [], edits=[{"id": 5, "days": ["Mon"], "time": "13:00", "rooms": [2], "enabled": False}])
    assert off["edits"][0]["string"].split("-")[1] == "0"


def test_a_new_task_can_start_off_and_defaults_on():
    r = ec.preview(ATTRS, [{"days": ["Mon"], "time": "13:00", "rooms": [2], "enabled": False},
                           {"days": ["Tue"], "time": "13:00", "rooms": [2]}], [])
    assert [t["string"].split("-")[1] for t in r["new_tasks"]] == ["0", "1"]


def test_preview_refuses_more_than_the_robot_task_cap():
    # The Dreame app refused task 11 at 10 tasks (owner screenshot 2026-12-05).
    adds = [{"days": ["Mon"], "time": "10:00", "rooms": [2]} for _ in range(ec.MAX_TASKS)]
    r = ec.preview(ATTRS, adds, [])
    assert r["ok"] is False and "10" in r["errors"][0] and "delete" in r["errors"][0].lower()


def test_preview_allows_exactly_the_cap_when_deletes_make_room():
    n = len(ec._tasks(ATTRS))
    adds = [{"days": ["Mon"], "time": "10:00", "rooms": [2]} for _ in range(ec.MAX_TASKS)]
    r = ec.preview(ATTRS, adds, [t["id"] for t in ec._tasks(ATTRS)])
    assert r["ok"] is True, (n, r["errors"])


def test_editor_has_map_schedule_history_and_settings_tabs():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "TABS = [['overview', 'Overview'], ['map', 'Map'], ['table', 'Map Table'], ['schedule', 'Schedule'], ['history', 'History'], ['settings', 'Settings']]" in html
    assert 'id="pane-map"' in html and 'id="pane-settings"' in html
    assert "click: function () { location.hash = x[0]; }" in html  # h() binds events by bare name, not onclick


def test_schedule_page_shows_a_tasks_counter_against_the_cap_and_warns_near_it():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "function taskCount()" in html and "S.data.max_tasks" in html
    assert "' of ' + " in html and "' warn'" in html and ".wsum.warn" in html


def test_header_has_a_pulsing_liveness_dot_that_respects_reduced_motion():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "class: 'live ' + (d.offline ? 'off' : 'on')" in html
    assert "@keyframes pulse" in html and "prefers-reduced-motion:no-preference" in html
    assert ".live.off{" in html


def _rooms_of(task):
    return ec.ds.room_settings(task["string"].split("-")[8].split(","))


def test_new_task_takes_per_room_suction_and_cycles_from_the_draft():
    add = {"days": ["Mon"], "time": "10:00", "rooms": [2, 11], "settings": {"2": [3, 2], "11": [0, 1]}}
    r = ec.preview(ATTRS, [add], [])
    assert r["ok"] is True, r["errors"]
    assert _rooms_of(r["new_tasks"][0]) == {2: (3, 2), 11: (0, 1)}


def test_edit_changes_one_room_and_keeps_the_other():
    edit = {"id": 5, "days": ["Mon"], "time": "13:00", "rooms": [2, 11], "settings": {"2": [1, 3]}}
    r = ec.preview(ATTRS, [], [], edits=[edit])
    assert r["ok"] is True, r["errors"]
    assert _rooms_of(r["edits"][0]) == {2: (1, 3), 11: (2, 1)}


def test_bad_suction_or_cycles_is_a_plain_error():
    add = {"days": ["Mon"], "time": "10:00", "rooms": [2], "settings": {"2": [4, 1]}}
    r = ec.preview(ATTRS, [add], [])
    assert r["ok"] is False and "suction" in r["errors"][0].lower()


def test_drawer_has_per_room_suction_and_cycles_controls_sent_with_the_draft():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    for marker in ("function origSettings(", "['Quiet', 'Standard', 'Intense', 'Max']", "settings: a.settings", "settings: e.settings",
                   "e.settings[id]", "'x' + n"):
        assert marker in html, marker
    assert "water" not in html.split("function renderDrawer")[1].split("function saveDraft")[0].lower()  # vacuum only


def test_drawer_shows_vacuum_selected_and_mop_modes_greyed_out_and_unclickable():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    drawer = html.split("function renderDrawer")[1].split("function saveDraft")[0]
    for marker in ("['Vacuum', true]", "['Mop', false]", "['Vac and Mop', false]", "'aria-disabled'", "Dora is vacuum only here"):
        assert marker in drawer, marker
    assert ".mode[aria-disabled=true]" in html
    assert (Path(__file__).parent.parent / "docs" / "DESIGN.md").exists()


def test_suction_and_cycles_are_icon_button_rows_not_selects():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    drawer = html.split("function renderDrawer")[1].split("function saveDraft")[0]
    assert "h('select'" not in drawer
    assert "function segRow(" in html and "role: 'radiogroup'" in html and "'aria-checked'" in html
    assert ".seg button[aria-checked=true]" in html


def test_week_stretches_multi_day_tasks_across_their_days_and_cards_show_settings():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    week = html.split("function renderWeek")[1].split("function renderBar")[0]
    assert "function runs(" in html and "grid-column" in week and "span" in week
    assert "function settingsText(" in html and "Vacuum" in html
    assert "grid-auto-flow:dense" in html


def test_plan_settings_file_gives_each_planned_room_its_suction_and_cycles(tmp_path):
    p = tmp_path / "plan.json"
    p.write_text('{"base_rooms": ["Zone A"], "week_extras": {}, "settings": {"Zone A": [2, 1]}}', encoding="utf-8")
    assert ec.ds.load_plan_settings(p) == {"Zone A": (2, 1)}
    q = tmp_path / "none.json"
    q.write_text('{"base_rooms": ["Zone A"], "week_extras": {}}', encoding="utf-8")
    assert ec.ds.load_plan_settings(q) == {}


def test_plan_settings_rejects_out_of_range(tmp_path):
    import pytest
    p = tmp_path / "plan.json"
    p.write_text('{"base_rooms": ["Zone A"], "week_extras": {}, "settings": {"Zone A": [9, 1]}}', encoding="utf-8")
    with pytest.raises(ValueError, match="suction"):
        ec.ds.load_plan_settings(p)


def test_plan_edit_attaches_planned_settings_to_each_add(monkeypatch):
    attrs = dict(ATTRS)
    names = list(dict.fromkeys(ec.ds.BASE_ROOMS + [n for ex in ec.ds.WEEK_EXTRAS.values() for n in ex]))
    attrs["rooms"] = {"M": [{"id": i + 2, "name": n} for i, n in enumerate(names)]}
    monkeypatch.setattr(ec.ds, "PLAN_SETTINGS", {ec.ds.BASE_ROOMS[0]: (2, 1)})
    e = ec.plan_edit(attrs)
    rid = next(r["id"] for r in ec.rooms_list(attrs) if r["name"] == ec.ds.BASE_ROOMS[0])
    assert e["adds"][0]["settings"][str(rid)] == [2, 1] or e["adds"][0]["settings"][rid] == [2, 1]


CAM = {"calibration_points": [{"vacuum": {"x": 0, "y": 0}, "map": {"x": 454, "y": 898}},
                              {"vacuum": {"x": 1000, "y": 0}, "map": {"x": 454, "y": 978}},
                              {"vacuum": {"x": 0, "y": 1000}, "map": {"x": 534, "y": 898}}],
       "rooms": {"1": {"room_id": 1, "name": "FALSE", "visibility": "Hidden", "x0": -5200, "y0": 9450, "x1": -300, "y1": 12000},
                 "2": {"room_id": 2, "name": "Zone A", "x0": -700, "y0": 3650, "x1": 2700, "y1": 6500}}}


def test_map_layout_turns_robot_coordinates_into_pixel_boxes_and_skips_hidden_rooms():
    lay = ec.map_layout(CAM)
    assert [r["id"] for r in lay["rooms"]] == [2]
    k = lay["rooms"][0]
    assert (k["name"], k["x"], k["y"], k["w"], k["h"]) == ("Zone A", 746, 842, 228, 272)


def test_map_layout_is_empty_without_calibration():
    assert ec.map_layout({"rooms": CAM["rooms"]}) == {"rooms": []}
    assert ec.map_layout(None) == {"rooms": []}


def test_map_pane_draws_the_robot_map_with_clickable_rooms_and_no_robot_actions():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "function renderMap(" in html and "/api/map" in html and "/api/map.png" in html
    pane = html.split("function renderMap(")[1].split("\nfunction ")[0]
    assert "aria-pressed" in pane and "S.mapSel" in pane
    assert "/api/apply" not in pane and "POST" not in pane
    assert "id=\"pane-map\"" in html and "Not built yet, and read-only first" not in html


def test_first_map_load_waits_for_the_first_state_read():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    boot = html.split("window.addEventListener('hashchange'")[1]
    assert "\nif (curTab() === 'map') loadMap();\nrefresh()" not in boot
    first = boot.split("refresh().then(function () {")[1]
    assert "mapTab()" in first.split("});")[0]  # room names exist before the note uses them


def test_map_setup_panel_is_vacuum_only_and_sends_nothing():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "function renderSetup(" in html
    panel = html.split("function renderSetup(")[1].split("\nfunction ")[0]
    assert "SUCTION" in panel and "selRows()" in panel
    assert "NO_MOP_TITLE" in panel and "disabled: i !== 0" in panel  # mop modes greyed in the Mode dropdown
    assert "/api/apply" not in panel  # the panel edits plan settings only, never the schedule
    assert "renderSetup()" in html.split("function renderMap(")[1].split("\nfunction ")[0]


def test_room_name_falls_back_to_the_map_names_when_the_robot_is_offline():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    fn = html.split("function roomName(")[1].split("\nfunction ")[0]
    assert "S.mapNames" in fn
    assert "S.mapNames" in html.split("function renderMap(")[1].split("\nfunction ")[0]


def test_tabs_remember_last_tab_use_arrow_keys_and_flag_pending_changes():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "localStorage" in html and "doradeck.tab" in html
    top = html.split("function renderTop()")[1].split("\nfunction ")[0]
    assert "ArrowRight" in top and "ArrowLeft" in top and "tabindex" in top
    assert "draftCount()" in top and "pending" in top


def test_add_buttons_are_disabled_while_the_robot_is_offline():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    week = html.split("function renderWeek(")[1].split("\nfunction ")[0]
    add = [l for l in week.splitlines() if "'+ Add '" in l][0]
    assert "disabled" in add and "offline" in add  # a write from an unknown schedule would replace the whole list


def test_ui_freezes_edits_on_saved_state_fits_map_and_hides_it_until_loaded():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "d.stale" in html.split("function renderBanners(")[1].split("\nfunction ")[0]
    drawer = html.split("function renderDrawer(")[1].split("\nfunction ")[0]
    assert "frozen" in drawer and "disabled: frozen" in drawer
    assert "max-height:max(240px,calc((100vh" in html and ".mapwrap.ready img{opacity:1}" in html
    assert "classList.add('ready')" in html and "stale_at" in html
    assert "Vac & Mop" in html and "Vacuum and mop" not in html


def test_room_picker_falls_back_to_map_names_or_explains_when_robot_has_no_rooms():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "function pickerRooms(" in html
    fn = html.split("function pickerRooms(")[1].split("\nfunction ")[0]
    assert "S.mapNames" in fn and "S.data.rooms" in fn
    drawer = html.split("function renderDrawer(")[1].split("\nfunction ")[0]
    assert "pickerRooms()" in drawer and "S.data.rooms" not in drawer
    assert "No rooms known yet" in drawer


def test_offline_is_a_red_header_pill_not_a_banner_unless_showing_saved_state():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert ".pill.down{" in html and ".live.off{background:#ef4444}" in html
    top = html.split("function renderTop()")[1].split("\nfunction ")[0]
    assert "pill' + (d.offline ? ' down'" in top
    banners = html.split("function renderBanners(")[1].split("\nfunction ")[0]
    assert "Home Assistant cannot reach the robot" not in banners
    assert "last saved state" in banners


def test_form_controls_use_the_app_font_and_a_styled_select():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "button,select,input,textarea{font:inherit" in html
    assert "select{appearance:none" in html


def test_map_has_a_fit_or_large_toggle_so_baked_in_labels_can_be_read():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    fn = html.split("function renderMap(")[1].split("\nfunction ")[0]
    assert "mapzoom" in fn and "wheel" in fn and "scale(" in fn and "Zoom in" in fn and "Zoom out" in fn  # magnifier, not a big mode
    assert ".mapview{" in html and "overflow:hidden" in html and ".mapscroll" not in html and ".mapwrap.big" not in html


def test_map_draws_its_own_room_labels_only_when_the_image_has_none():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert ".mapwrap .room .tag{display:none}" in html and ".mapwrap.own .room .tag{display:block;" in html
    fn = html.split("function renderMap(")[1].split("\nfunction ")[0]
    assert "classList.add('own')" in fn and "m.stale_at" in fn
    assert "class: 'tag'" in fn


def test_settings_pane_is_robot_settings_only_and_read_only():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert 'id="settings-body"' in html and "function renderSettings(" in html
    fn = html.split("function renderSettings(")[1].split("\nfunction ")[0]
    assert "robot_settings" in fn and "t.rooms" not in fn and "SUCTION[" not in fn  # no schedule duplicate
    assert "/api/apply" not in fn and "fetch(" not in fn and "POST" not in fn


def test_table_tab_has_editable_cells_and_no_remove_order_button():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "Remove cleaning order" not in html and "/api/room-edit" in html
    fn = html.split("function roomTable(")[1].split("\nfunction ")[0]
    assert "select" in fn and "sortBody" in fn and "aria-sort" in fn


def test_map_panel_does_not_shift_and_selection_is_disabled_offline():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert ".mapfoot{display:flex" in html and "mapfoot'}, note)" in html  # the note sits full width below both columns, never inside the map column
    assert ".setup{flex:0 0 300px" in html
    fn = html.split("function renderMap(")[1].split("\nfunction ")[0]
    assert "disabled: offline" in fn and "mapleft" in fn
    panel = html.split("function renderSetup(")[1].split("\nfunction ")[0]
    assert "disabled: offline" in panel or "disabled: S.data" in panel


def test_header_shows_robot_name_and_last_known_battery():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    fn = html.split("function renderTop(")[1].split("\nfunction ")[0]
    assert "d.robot.name" in fn
    assert "last known" in fn


def test_large_map_button_is_a_corner_overlay():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert ".mapctl{position:absolute;top:10px;right:10px" in html
    fn = html.split("function renderMap(")[1].split("\nfunction ")[0]
    assert "'mapctl'" in fn and "aria-label" in fn and "moved" in fn  # a drag pans, never picks a room


def test_setup_panel_stays_right_of_a_large_map():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "@media (min-width:1200px){.mapcols{grid-template-columns:auto minmax(340px,1fr)}}" in html  # panels sit beside the map only when there is room
    assert ".mapside{height:0;min-height:100%" in html  # the right column matches the map's height, never taller
    assert ".mapleft{flex:0 1 auto;min-width:0" in html  # the setup panel hugs the map
    assert "dragstart" in html and "draggable: 'false'" in html  # native image drag would break panning
    assert "grid-template-columns:repeat(2,minmax(0,1fr))" in html  # Room setup and Cleaning order side by side
    assert "data-f=suction" in html and "data-f=cycles" in html  # colour coded, darker means more


def test_room_table_columns_are_sortable_and_the_map_reloads_when_the_robot_returns():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    fn = html.split("function roomTable(")[1].split("\nfunction ")[0]
    assert "aria-sort" in fn and "'Sort by '" in fn and "S.sort" in fn
    assert "was[0] !== !!r.json.offline" in html and "loadMap" in html.split("function refresh(")[1].split("\nS.mapSel")[0]
    assert "visibilitychange" in html


def test_map_cache_skips_saved_maps_and_resets_after_a_write():
    import doradeck_edit as de
    calls = []
    seq = iter([({"a": 1}, b"png", "2026-12-05T21:00:00"), ({"a": 2}, b"png"), ({"a": 3}, b"png")])
    get = de.cached(lambda: calls.append(1) or next(seq))
    assert len(get()) == 3 and len(get()) == 2  # the dated saved map was not kept, so the live one came straight after
    assert get()[0] == {"a": 2}  # live map is reused within the ttl
    get.reset()
    assert get()[0] == {"a": 3}  # a write drops it, so the next read is fresh


def test_settings_pane_links_to_ha_device_page():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    fn = html.split("function renderSettings(")[1].split("\nfunction ")[0]
    assert "ha_device_url" in fn and "noopener" in fn
    assert "halink" in fn


def test_ha_link_is_a_nowrap_button_on_its_own_line():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert ".halink{display:inline-block;white-space:nowrap" in html
    fn = html.split("function renderSettings(")[1].split("\nfunction ")[0]
    assert "halink" in fn


def test_settings_pane_is_not_width_capped():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "#pane-settings,#pane-table{max-width:none}" in html


def test_header_map_and_plan_rules():
    from pathlib import Path
    html = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "'Live'" not in html  # only the offline state is shown
    assert "'Tasks '" not in html and "class: 'wsum" in html  # header chips are the same on every tab; the counter lives on the Schedule page
    assert "white-space:nowrap;padding-left:10px" in html  # Vac / Mop / Vac & Mop never wrap
    assert "body[data-tab=map]{overflow:hidden}" in html  # the Map tab never shows a page scrollbar
    assert "text: 'Load weekly plan', disabled:" in html


def test_sequence_after_inserts_moves_and_removes():
    orders = {"1": 1, "2": 2, "3": 0}
    assert ec.sequence_after(orders, 3, 1) == [3, 1, 2]
    assert ec.sequence_after(orders, 1, 2) == [2, 1]
    assert ec.sequence_after(orders, 2, None) == [1]
    assert ec.sequence_after(orders, 3, 99) == [1, 2, 3]


def test_set_room_setting_saves_validates_and_backs_up(tmp_path):
    import json
    import planner
    f = tmp_path / "planner.json"
    f.write_text(json.dumps({"room_settings": {"Zone L": [1, 1]}}), encoding="utf-8")
    out = planner.set_room_setting("Zone L", 2, 3, path=f, backup_dir=tmp_path / "bk")
    assert out["Zone L"] == (2, 3) or list(out["Zone L"]) == [2, 3]
    assert json.loads(f.read_text(encoding="utf-8"))["room_settings"]["Zone L"] == [2, 3]
    assert list((tmp_path / "bk").glob("planner-*.json"))
    with pytest.raises(planner.PlannerError):
        planner.set_room_setting("Zone L", 9, 1, path=f, backup_dir=tmp_path / "bk")


def test_set_weekly_saves_validates_and_backs_up(tmp_path):
    import json
    import planner
    f = tmp_path / "planner.json"
    f.write_text(json.dumps({"cleans_per_week": {"Zone L": 1}}), encoding="utf-8")
    out = planner.set_weekly("Zone L", 2, path=f, backup_dir=tmp_path / "bk")
    assert out["Zone L"] == 2
    assert json.loads(f.read_text(encoding="utf-8"))["cleans_per_week"]["Zone L"] == 2
    assert list((tmp_path / "bk").glob("planner-*.json"))
    with pytest.raises(planner.PlannerError):
        planner.set_weekly("Zone L", 8, path=f, backup_dir=tmp_path / "bk")
    assert json.loads(f.read_text(encoding="utf-8"))["cleans_per_week"]["Zone L"] == 2  # a refused value writes nothing
    assert "Zone L" not in planner.set_weekly("Zone L", None, path=f)


def test_room_table_rows_carry_weekly_and_daily():
    cam = {"rooms": {"1": {"room_id": 1, "name": "Zone A"}, "2": {"room_id": 2, "name": "Zone K"}, "3": {"room_id": 3, "name": "Zone P"}}}
    rows = {r["name"]: r for r in ec.room_table(cam, None, {}, {"Zone K": 2}, ["Zone A"])}
    assert rows["Zone A"]["daily"] and rows["Zone A"]["weekly"] == 7
    assert rows["Zone K"]["weekly"] == 2 and not rows["Zone K"]["daily"]
    assert rows["Zone P"]["weekly"] == 1


def test_a_saved_per_week_wins_over_the_daily_set():
    cam = {"rooms": {"1": {"room_id": 1, "name": "Zone N B"}}}
    two = ec.room_table(cam, None, {}, {"Zone N B": 2}, ["Zone N B"])[0]
    assert two["weekly"] == 2 and two["daily"] is False
    seven = ec.room_table(cam, None, {}, {"Zone N B": 7}, ["Zone N B"])[0]
    assert seven["weekly"] == 7 and seven["daily"] is True
    seven_only = ec.room_table(cam, None, {}, {"Zone N B": 7}, [])[0]
    assert seven_only["weekly"] == 7 and seven_only["daily"] is True
    none = ec.room_table(cam, None, {}, {}, ["Zone N B"])[0]
    assert none["weekly"] == 7 and none["daily"] is True


def test_editor_page_has_per_week_column_totals_and_info_panel():
    from pathlib import Path
    html = (Path(ec.__file__).parent / "editor_ui.html").read_text(encoding="utf-8")
    assert "['Per week', 'weekly']" in html and "'Totals'" in html and "roominfo" in html


def test_map_layout_places_the_robot_in_image_pixels_when_known():
    cam = dict(CAM, vacuum_position={"x": 1000, "y": 1000})
    assert ec.map_layout(cam)["robot"] == {"x": 534, "y": 978}
    assert "robot" not in ec.map_layout(CAM)


def test_room_mode_names_each_code_and_treats_anything_else_as_unknown():
    names = {0: "Vac", 1: "Mop", 2: "Vac & Mop", 3: "Mop after vac"}
    for code, name in names.items():
        assert ec.room_mode({"cleaning_mode": code}) == code
        assert ec.MODE_NAMES[code] == name
    for junk in ({}, {"cleaning_mode": None}, {"cleaning_mode": "0"}, {"cleaning_mode": True}, {"cleaning_mode": 4}, {"cleaning_mode": 1.0}):
        assert ec.room_mode(junk) is None
    cam = {"rooms": {"1": {"room_id": 1, "name": "Zone K", "cleaning_mode": 2, "visibility": "Visible"},
                     "2": {"room_id": 2, "name": "Zone L", "visibility": "Visible"}}}
    rows = {r["name"]: r for r in ec.room_table(cam)}
    assert (rows["Zone K"]["mode"], rows["Zone K"]["mode_name"]) == (2, "Vac & Mop")
    assert (rows["Zone L"]["mode"], rows["Zone L"]["mode_name"]) == (None, None)


def test_saved_floor_map_rooms_expose_mode_and_mode_name_too():
    cam = dict(CAM, rooms={"2": dict(CAM["rooms"]["2"], cleaning_mode=3)})
    room = ec.map_layout(cam)["rooms"][0]
    assert (room["mode"], room["mode_name"]) == (3, "Mop after vac")


def test_plan_edit_leaves_tasks_the_robot_already_holds_alone():
    attrs = dict(ATTRS)
    names = list(dict.fromkeys(ec.ds.BASE_ROOMS + [n for ex in ec.ds.WEEK_EXTRAS.values() for n in ex]))
    attrs["rooms"] = {"M": [{"id": i + 2, "name": n} for i, n in enumerate(names)]}
    first = ec.plan_edit(attrs)
    by_id = {r["id"]: r["name"] for r in ec.rooms_list(attrs)}
    strings = [ec._build(attrs, by_id, 40 + i, a, "task")[0]["string"] for i, a in enumerate(first["adds"])]
    attrs["schedule"] = ";".join(strings)
    again = ec.plan_edit(attrs)
    assert again["adds"] == [] and again["deletes"] == []
    attrs["schedule"] = ";".join(strings[1:])  # one planned task missing: only that one is added
    one = ec.plan_edit(attrs)
    assert len(one["adds"]) == 1 and one["deletes"] == []


SRC = Path(__file__).resolve().parent.parent / "src"  # anchored to this file, so pytest works from any cwd


def test_layout_rooms_carry_their_map_colour_name():
    assert ec.ROOM_COLORS == {0: "blue", 1: "yellow", 2: "lightblue", 3: "green"}
    html = (SRC / "editor_ui.html").read_text(encoding="utf-8")
    assert "S.colorOf[r.name] = r.color" in html and "[data-c=yellow]" in html


def test_every_room_change_path_writes_a_room_log_line():
    src = (SRC / "doradeck_edit.py").read_text(encoding="utf-8")
    assert src.count("self._room_log(") >= 8  # weekly, suction/cycles local, robot ok/fail, mode ok/fail, order ok/fail
    assert "room-log.log" in src


def _bordered_png():
    import io
    from PIL import Image
    im = Image.new("RGBA", (200, 100), (213, 221, 224, 255))
    for x in range(60, 120):
        for y in range(30, 70):
            im.putpixel((x, y), (250, 220, 120, 255))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def test_crop_map_trims_the_empty_border_and_shifts_rooms_and_robot():
    import io
    from PIL import Image
    layout = {"rooms": [{"id": 1, "name": "A", "x": 70, "y": 40, "w": 20, "h": 10}], "robot": {"x": 80, "y": 50}}
    png, out = ec.crop_map(_bordered_png(), layout)
    w, h = Image.open(io.BytesIO(png)).size
    assert (w, h) == (80, 60)  # 60x40 map plus the 10px pad each side
    assert out["rooms"][0]["x"] == 70 - 50 and out["rooms"][0]["y"] == 40 - 20
    assert out["robot"] == {"x": 30, "y": 30}


def test_crop_map_never_cuts_a_room_box_and_leaves_bad_input_alone():
    layout = {"rooms": [{"id": 1, "name": "A", "x": 5, "y": 5, "w": 190, "h": 90}]}
    png = _bordered_png()
    assert ec.crop_map(png, layout) == (png, layout)  # the room fills the image, no gain
    assert ec.crop_map(b"not a png", {"rooms": []}) == (b"not a png", {"rooms": []})


def test_live_room_settings_reads_the_robots_own_per_room_values():
    states = {"select.dora_l40_room_2_suction_level": "strong", "select.dora_l40_room_2_cleaning_times": "3x",
              "select.dora_l40_room_5_suction_level": "unavailable", "select.dora_l40_room_5_cleaning_times": "2x"}
    get = states.get
    assert ec.live_room_settings(get, "vacuum.dora_l40", 2) == (2, 3)
    assert ec.live_room_settings(get, "vacuum.dora_l40", 5) == (None, 2)
    assert ec.live_room_settings(get, "vacuum.dora_l40", 9) == (None, None)
    assert [ec.live_room_settings({"select.d_room_1_suction_level": n}.get, "vacuum.d", 1)[0] for n in ("quiet", "standard", "strong", "turbo")] == [0, 1, 2, 3]


def test_sequence_after_ignores_orders_that_are_not_numbers():
    """BL-150: a live order of 'Not set' or junk must not crash; such a room is simply left out of the order."""
    assert ec.sequence_after({1: "Not set", 2: 1, 3: "x", "4": 2}, 5, 1) == [5, 2, 4]
    assert ec.sequence_after({1: "", 2: None, 3: 0}, 5, None) == []


def test_room_table_prefers_the_robots_live_suction_and_passes_over_the_plan():
    """BL-154: the table shows what the robot holds; the plan only fills a gap."""
    cam = {"rooms": {"1": {"name": "A", "room_id": 1}, "2": {"name": "B", "room_id": 2}}}
    rows = {r["name"]: r for r in ec.room_table(cam, settings={"A": (0, 1), "B": (2, 3)}, live={"A": (3, None), "B": (None, None)})}
    assert (rows["A"]["suction_id"], rows["A"]["cycles"], rows["A"]["suction"]) == (3, 1, ec.SUCTION_NAMES[3])
    assert (rows["B"]["suction_id"], rows["B"]["cycles"]) == (2, 3)
    assert ec.room_table(cam, settings={"A": (0, 1)})[0]["suction_id"] == 0  # no live values: unchanged


def _blurred_two_tone():
    import io
    import numpy as np
    from PIL import Image, ImageFilter
    a = np.zeros((60, 60, 3), np.uint8)
    a[:] = (240, 200, 80)
    a[:, 30:] = (120, 160, 220)
    buf = io.BytesIO()
    Image.fromarray(a).filter(ImageFilter.GaussianBlur(3)).save(buf, "PNG")
    return buf.getvalue()


def test_sharpen_map_snaps_blurred_edges_to_the_main_colours_and_keeps_size():
    import io
    from PIL import Image
    blurred = _blurred_two_tone()
    out = ec.sharpen_map(blurred, min_share=0.1)  # a tiny fixture: flat fills are 40% of pixels each
    before = Image.open(io.BytesIO(blurred)).convert("RGB")
    after = Image.open(io.BytesIO(out)).convert("RGB")
    assert after.size == before.size
    assert len(set(before.getdata())) > 10 and len(set(after.getdata())) <= 4
    assert after.getpixel((5, 30)) == (240, 200, 80) and after.getpixel((55, 30)) == (120, 160, 220)


def test_sharpen_map_returns_bad_input_unchanged_and_never_raises():
    assert ec.sharpen_map(b"not a png") == b"not a png"
    assert ec.sharpen_map(b"") == b""


def _plan_attrs(extra_tasks=()):
    attrs = copy.deepcopy(ATTRS)
    names = list(dict.fromkeys(ec.ds.BASE_ROOMS + [n for ex in ec.ds.WEEK_EXTRAS.values() for n in ex]))
    attrs["rooms"] = {"M": [{"id": i + 2, "name": n} for i, n in enumerate(names)]}
    attrs["schedule"] = list(attrs["schedule"]) + list(extra_tasks)
    return attrs


HAND_MADE = {"id": 31, "enabled": True, "invalid": False, "time": "11:00", "repeats": "0010000", "once": False,
             "map_id": "1", "suction_level": 1, "water_volume": 0, "options": ["1124208898"]}


def test_plan_edit_keeps_tasks_the_plan_does_not_know_and_flags_them():
    e = ec.plan_edit(_plan_attrs([HAND_MADE]))
    assert 31 not in e["deletes"]
    assert [u["id"] for u in e["unknown"]] == [31]
    assert e["unknown"][0]["reason"] == "not in the plan" and e["unknown"][0]["time"] == "11:00"
    assert e["unknown"][0]["room_names"]


def test_plan_edit_gives_every_replaced_task_and_add_a_reason():
    e = ec.plan_edit(_plan_attrs([HAND_MADE]))
    assert sorted(e["deletes"]) == [5, 11]
    assert all(e["delete_reasons"][i] for i in (5, 11))
    assert "14:00" in e["delete_reasons"][11]
    assert all(a["reason"] for a in e["adds"])


def test_preview_gives_every_row_a_reason_and_names_deleted_rooms():
    reasons = {"deletes": {5: "plan replaces it", 11: "plan moves Mon-Fri to 14:00"}}
    pv = ec.preview(ATTRS, [{"days": ["Mon"], "time": "13:00", "rooms": [2], "reason": "plan adds it"}], [5, 11], reasons=reasons)
    assert pv["ok"]
    assert pv["new_tasks"][0]["reason"] == "plan adds it"
    by_id = {d["id"]: d for d in pv["deletes"]}
    assert by_id[5]["room_names"] == ["Zone A", "Zone D"] or by_id[5]["room_names"]
    assert "Room " not in " ".join(by_id[5]["room_names"])
    assert by_id[5]["reason"] == "plan replaces it"
    assert by_id[11]["room_names"] == [] and by_id[11]["global"] is True


def test_preview_default_reasons_when_none_given():
    pv = ec.preview(ATTRS, [{"days": ["Mon"], "time": "13:00", "rooms": [2]}], [11],
                    edits=[{"id": 5, "days": ["Mon"], "time": "13:00", "rooms": [2]}])
    assert pv["new_tasks"][0]["reason"] and pv["edits"][0]["reason"] and pv["deletes"][0]["reason"]


def test_preview_cap_error_still_plain_when_unknown_tasks_are_kept():
    attrs = copy.deepcopy(ATTRS)
    attrs["schedule"] = [dict(HAND_MADE, id=20 + i) for i in range(10)]
    pv = ec.preview(attrs, [{"days": ["Mon"], "time": "13:00", "rooms": [2]}], [])
    assert not pv["ok"] and "at most 10 tasks" in pv["errors"][0]


def test_frequency_sequence_puts_daily_first_then_twice_then_once_keeping_current_order_within_a_group():
    rows = [{"id": 1, "name": "A", "weekly": 1, "order": 3}, {"id": 2, "name": "B", "weekly": 7, "order": None},
            {"id": 3, "name": "C", "weekly": 2, "order": 2}, {"id": 4, "name": "D", "weekly": 2, "order": 1},
            {"id": 5, "name": "E", "weekly": 1, "order": None}, {"id": None, "name": "F", "weekly": 7, "order": None}]
    assert ec.frequency_sequence(rows) == [2, 4, 3, 1, 5]   # no-id room skipped; D(1) before C(2); unset order last, then by name
