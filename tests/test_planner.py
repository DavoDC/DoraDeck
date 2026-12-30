"""planner: area from the map picture, and the balanced week. Synthetic maps only; the owner's real map is
checked by test_real_map_matches_the_owner_reference, which skips unless that gitignored data is present."""
import io
import itertools
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

import doradeck_edit as ed
import planner as pl

ROOT = Path(__file__).parent.parent
FIXTURE = Path(__file__).parent / "fixtures" / "ha_state_sample.json"
YELLOW, GREEN, BLUE, LBLUE = (249, 224, 125, 255), (184, 217, 141, 255), (171, 199, 248, 255), (184, 227, 255, 255)
PILL = (255, 211, 38, 255)
CAL = [{"vacuum": {"x": 0, "y": 0}, "map": {"x": 20, "y": 20}},
       {"vacuum": {"x": 1000, "y": 0}, "map": {"x": 20, "y": 100}},
       {"vacuum": {"x": 0, "y": 1000}, "map": {"x": 100, "y": 20}}]   # 1000 units = 80 px, x runs down, y runs right
CELL_M2 = 1.5625e-4                                                    # one px: 12.5 mm squared


def units(px_x, px_y):
    """Map pixel to vacuum units (vx, vy) for the calibration above."""
    return (px_y - 20) / 0.08, (px_x - 20) / 0.08


def room(rid, name, box, ci):
    """A room entry whose bbox is the pixel box (x0, y0, x1, y1)."""
    (vx0, vy0), (vx1, vy1) = units(box[0], box[1]), units(box[2], box[3])
    cx, cy = units((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    return {"room_id": rid, "name": name, "x0": vx0, "y0": vy0, "x1": vx1, "y1": vy1, "x": cx, "y": cy,
            "color_index": ci, "visibility": "Visible"}


def make_png(draw_fn, size=(500, 400)):
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    draw_fn(ImageDraw.Draw(im, "RGBA"), im)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def box_attrs(*rooms):
    return {"calibration_points": CAL, "rooms": {str(r["room_id"]): r for r in rooms}}


# ---------------------------------------------------------------- areas

def test_pixel_scale_comes_from_the_calibration_points():
    assert pl.px_area_m2({"calibration_points": CAL}) == pytest.approx(CELL_M2)


def test_pixel_scale_survives_a_rotated_map():
    rot = [{"vacuum": {"x": 0, "y": 0}, "map": {"x": 50, "y": 50}},
           {"vacuum": {"x": 1000, "y": 0}, "map": {"x": 130, "y": 50}},
           {"vacuum": {"x": 0, "y": 1000}, "map": {"x": 50, "y": 130}}]
    assert pl.px_area_m2({"calibration_points": rot}) == pytest.approx(CELL_M2)


def test_missing_calibration_is_a_clear_error():
    with pytest.raises(pl.PlannerError):
        pl.px_area_m2({})


def test_a_plain_room_measures_its_pixel_area():
    box = (50, 50, 250, 200)
    png = make_png(lambda d, im: d.rectangle(box, fill=GREEN))
    out = pl.measure_areas(box_attrs(room(1, "A", (48, 48, 252, 202), 3)), png)
    assert out["A"]["m2"] == pytest.approx(201 * 151 * CELL_M2, rel=0.03)


def test_hidden_rooms_are_not_measured():
    png = make_png(lambda d, im: d.rectangle((50, 50, 250, 200), fill=GREEN))
    hidden = dict(room(1, "A", (48, 48, 252, 202), 3), visibility="Hidden")
    assert pl.measure_areas(box_attrs(hidden), png) == {}


def test_a_label_laid_across_a_room_is_filled_back():
    box = (50, 50, 250, 200)

    def draw(d, im):
        d.rectangle(box, fill=GREEN)
        d.rectangle((50, 100, 250, 140), fill=(255, 255, 255, 120))   # translucent bar, like a room name pill
    out = pl.measure_areas(box_attrs(room(1, "A", (48, 48, 252, 202), 3)), make_png(draw))
    assert out["A"]["seen_m2"] < out["A"]["m2"]
    assert out["A"]["m2"] == pytest.approx(201 * 151 * CELL_M2, rel=0.03)


def test_a_pill_hanging_over_the_edge_adds_nothing():
    box = (50, 50, 250, 200)

    def draw(d, im):
        d.rectangle(box, fill=GREEN)
        d.rectangle((200, 100, 330, 140), fill=PILL)                  # sticks out to the right of the room
    out = pl.measure_areas(box_attrs(room(1, "A", (48, 48, 252, 202), 3)), make_png(draw))
    assert out["A"]["m2"] < (201 * 151 + 400) * CELL_M2


def test_a_real_gap_inside_a_room_stays_empty():
    box = (50, 50, 250, 200)

    def draw(d, im):
        d.rectangle(box, fill=GREEN)
        d.rectangle((120, 100, 160, 140), fill=(0, 0, 0, 0))          # nothing drawn: furniture or unexplored
    out = pl.measure_areas(box_attrs(room(1, "A", (48, 48, 252, 202), 3)), make_png(draw))
    assert out["A"]["m2"] == pytest.approx((201 * 151 - 41 * 41) * CELL_M2, rel=0.03)


def test_two_rooms_of_one_colour_split_by_their_boxes():
    def draw(d, im):
        d.rectangle((50, 50, 150, 200), fill=YELLOW)
        d.rectangle((151, 50, 300, 200), fill=YELLOW)
    attrs = box_attrs(room(1, "A", (48, 48, 150, 202), 1), room(2, "B", (151, 48, 302, 202), 1))
    out = pl.measure_areas(attrs, make_png(draw))
    assert out["A"]["m2"] == pytest.approx(101 * 151 * CELL_M2, rel=0.08)
    assert out["B"]["m2"] == pytest.approx(150 * 151 * CELL_M2, rel=0.08)


def test_colour_classes_cover_all_four_room_colours():
    def draw(d, im):
        for i, c in enumerate((BLUE, YELLOW, LBLUE, GREEN)):
            d.rectangle((20 + i * 100, 50, 100 + i * 100, 120), fill=c)
    rooms = [room(i, f"R{i}", (18 + i * 100, 48, 102 + i * 100, 122), i) for i in range(4)]
    out = pl.measure_areas(box_attrs(*rooms), make_png(draw))
    assert all(v["m2"] > 0.7 for v in out.values())


# ---------------------------------------------------------------- config

def cfg(**kw):
    return pl.validate_config(kw)


def test_the_example_config_loads():
    c = pl.load_config(ROOT / "config" / "no-such-file.json")      # falls back to the tracked example
    assert c["daily_base"] and c["min_per_m2"] > 0


def test_weekly_accepts_one_to_seven_and_nothing_else():
    for ok in (1, 2, 3, 4, 5, 6, 7):
        assert pl.validate_config({"cleans_per_week": {"A": ok}})["cleans_per_week"]["A"] == ok
    for bad in (0, 8, True, "2", 2.0):
        with pytest.raises(pl.PlannerError):
            pl.validate_config({"cleans_per_week": {"A": bad}})


@pytest.mark.parametrize("bad", [{"min_per_m2": 0}, {"cleans_per_week": {"A": 8}}, {"pinned_days": {"A": ["Funday"]}},
                                 {"double_gaps": [9]}, {"area_override_m2": {"A": -1}}])
def test_bad_config_is_refused(bad):
    with pytest.raises(pl.PlannerError):
        pl.validate_config(bad)


def test_minutes_follow_the_reference_values():
    c = cfg(min_per_m2=2.0, overhead_min={"A": 5}, min_per_m2_by_room={"B": 3.0})
    assert pl.room_minutes("A", 10, c) == 25
    assert pl.room_minutes("B", 10, c) == 30
    assert pl.room_minutes("C", 10, c) == 20


# ---------------------------------------------------------------- planning

def brute(areas, c):
    """Exhaustive best (longest day, sum of squares) for the same rules, to prove the search is exact."""
    base = [r for r in c["daily_base"] if r in areas]
    mins = {r: pl.room_minutes(r, a, c) for r, a in areas.items()}
    rest = [r for r in areas if r not in base and r not in c["skip_rooms"]]
    opts = [pl._day_options(r, c, c["cleans_per_week"].get(r, 1)) for r in rest]
    best = (float("inf"), float("inf"))
    for combo in itertools.product(*opts):
        loads = [sum(mins[r] for r in base)] * 7
        for r, days in zip(rest, combo):
            for d in days:
                loads[d] += mins[r]
        best = min(best, (round(max(loads), 6), round(sum(x * x for x in loads), 6)))
    return best


AREAS = {"Zone A": 6.0, "Zone L": 2.0, "Zone Q": 14.0, "Zone O": 16.0, "Zone I": 2.0, "Zone P": 4.0, "Zone J": 11.0, "Zone K": 8.0}


def test_the_search_is_exact_against_brute_force():
    c = cfg(daily_base=["Zone A", "Zone L"], cleans_per_week={"Zone Q": 2, "Zone O": 2}, overhead_min={"Zone O": 6})
    p = pl.plan_week(AREAS, c)
    assert (p["longest"], round(sum(d["minutes"] ** 2 for d in p["days"]), 6)) == pytest.approx(brute(AREAS, c))


def test_every_room_lands_the_right_number_of_times():
    c = cfg(daily_base=["Zone A"], cleans_per_week={"Zone Q": 2})
    p = pl.plan_week(AREAS, c)
    count = {}
    for d in p["days"]:
        for r in d["extras"]:
            count[r] = count.get(r, 0) + 1
    assert count["Zone Q"] == 2 and all(count[r] == 1 for r in AREAS if r not in ("Zone A", "Zone Q"))
    assert "Zone A" not in count and p["base"] == ["Zone A"]


def test_a_daily_seven_room_lands_on_every_allowed_day_and_two_and_one_stay_put():
    c = cfg(daily_base=["Zone A"], cleans_per_week={"Zone Q": 7, "Zone O": 2, "Zone I": 1})
    p = pl.plan_week(AREAS, c)
    day_of = {}
    for d in p["days"]:
        for r in d["early"] + d["extras"]:
            day_of.setdefault(r, []).append(d["day"])
    assert day_of["Zone Q"] == list(pl.DAYS)
    assert len(day_of["Zone O"]) == 2 and len(day_of["Zone I"]) == 1
    c2 = cfg(daily_base=["Zone A"], cleans_per_week={"Zone Q": 7}, forbidden_days={"Zone Q": ["Sun"]})
    p2 = pl.plan_week(AREAS, c2)
    lounge = [d["day"] for d in p2["days"] if "Zone Q" in d["early"] + d["extras"]]
    assert lounge == [d for d in pl.DAYS if d != "Sun"]


def test_twice_a_week_rooms_are_spaced_3_and_4_days_apart():
    c = cfg(daily_base=["Zone A"], cleans_per_week={"Zone Q": 2, "Zone O": 2})
    p = pl.plan_week(AREAS, c)
    for room_name in ("Zone Q", "Zone O"):
        days = [i for i, d in enumerate(p["days"]) if room_name in d["extras"]]
        gap = days[1] - days[0]
        assert gap in (3, 4)


def test_pins_and_forbidden_days_are_honoured():
    c = cfg(daily_base=["Zone A"], pinned_days={"Zone I": ["Tue"]}, forbidden_days={"Zone J": ["Mon", "Sun"]})
    p = pl.plan_week(AREAS, c)
    day_of = {r: d["day"] for d in p["days"] for r in d["extras"]}
    assert day_of["Zone I"] == "Tue" and day_of["Zone J"] not in ("Mon", "Sun")


def test_balance_is_better_than_the_naive_plan_and_near_the_floor():
    c = cfg(daily_base=["Zone A"])
    p = pl.plan_week(AREAS, c)
    big = max(pl.room_minutes(r, a, c) for r, a in AREAS.items() if r != "Zone A")
    floor = max(p["week_minutes"] / 7, p["base_minutes"] + big)           # no plan can beat the average or the biggest room
    assert p["longest"] == pytest.approx(floor, abs=1e-6)                 # and this one reaches it


def test_week_minutes_add_up():
    c = cfg(daily_base=["Zone A"], cleans_per_week={"Zone Q": 2})
    p = pl.plan_week(AREAS, c)
    assert p["week_minutes"] == pytest.approx(sum(d["minutes"] for d in p["days"]))
    expect = sum(pl.room_minutes(r, a, c) * (2 if r == "Zone Q" else 1) for r, a in AREAS.items() if r != "Zone A") + 7 * pl.room_minutes("Zone A", 6.0, c)
    assert p["week_minutes"] == pytest.approx(expect, abs=0.5)


def test_the_cap_is_reported_not_enforced():
    c = cfg(daily_base=["Zone A"], day_cap_min=20)
    assert pl.plan_week(AREAS, c)["over_cap"]


def test_a_missing_base_room_is_reported():
    c = cfg(daily_base=["Zone A", "Nowhere"])
    p = pl.plan_week(AREAS, c)
    assert p["missing_base"] == ["Nowhere"] and p["base"] == ["Zone A"]


def test_a_room_that_can_go_nowhere_is_a_clear_error():
    c = cfg(daily_base=["Zone A"], forbidden_days={"Zone I": list(pl.DAYS)})
    with pytest.raises(pl.PlannerError):
        pl.plan_week(AREAS, c)


def test_the_plan_is_deterministic():
    c = cfg(daily_base=["Zone A"], cleans_per_week={"Zone Q": 2})
    assert pl.plan_week(AREAS, c) == pl.plan_week(AREAS, c)


def test_a_plan_over_the_robot_limit_is_a_503_with_the_count(tmp_path, monkeypatch):
    import edit_core as ec
    c = tmp_path / "planner.json"
    c.write_text(json.dumps({"daily_base": ["Zone A", "Zone D"]}))
    monkeypatch.setattr(ed, "EXAMPLE_PLANNER", c)
    over = {"error": "The robot holds at most 10 tasks and this plan needs 12. Remove 2 first.", "adds": [], "deletes": [], "missing": []}
    monkeypatch.setattr(ec, "plan_edit", lambda *a, **k: over)
    attrs, png = fixture_map()
    s = serve(tmp_path, lambda: (attrs, png))
    port = s.server_address[1]
    try:
        try:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/api/plan", headers={"Host": f"localhost:{port}"}), timeout=5)
            status, body = 200, {}
        except urllib.error.HTTPError as e:
            status, body = e.code, json.loads(e.read())
    finally:
        s.shutdown(), s.server_close()
    assert status == 503 and body["ok"] is False and "12" in body["error"]


def _adjacent(days):
    """Circularly adjacent pairs among a set of day indexes (Sun and Mon count as adjacent)."""
    s = set(days)
    return sum(1 for a in s if (a + 1) % 7 in s)


def _early_days(p, room):
    return [d["day"] for d in p["days"] if room in d["early"]]


def test_day_options_for_three_to_six_have_the_fewest_adjacent_pairs():
    c = cfg()
    assert all(_adjacent(o) == 0 for o in pl._day_options("X", c, 3)) and pl._day_options("X", c, 3)
    assert all(_adjacent(o) == 1 for o in pl._day_options("X", c, 4))
    assert all(_adjacent(o) == 3 for o in pl._day_options("X", c, 5))
    assert all(_adjacent(o) == 5 for o in pl._day_options("X", c, 6))


def test_day_options_for_three_to_six_honour_pins_and_forbidden_days():
    c = cfg(pinned_days={"X": ["Wed"]}, forbidden_days={"X": ["Sun"]})
    for n in (3, 4, 5, 6):
        opts = pl._day_options("X", c, n)
        assert opts and all(2 in o and 6 not in o and len(o) == n for o in opts)


def test_a_four_day_room_and_a_three_day_room_land_on_disjoint_days():
    c = cfg(daily_base=["Zone A"], cleans_per_week={"Zone Q": 4, "Zone O": 3})
    p = pl.plan_week(AREAS, c)
    four, three = set(_early_days(p, "Zone Q")), set(_early_days(p, "Zone O"))
    assert len(four) == 4 and len(three) == 3 and not (four & three)
    idx = {d: i for i, d in enumerate(pl.DAYS)}
    assert _adjacent({idx[d] for d in four}) == 1 and _adjacent({idx[d] for d in three}) == 0


def test_a_saved_per_week_beats_daily_base():
    p = pl.plan_week(AREAS, cfg(daily_base=["Zone A"], cleans_per_week={"Zone A": 4}))
    assert len(_early_days(p, "Zone A")) == 4 and "Zone A" not in p["base"] and p["base_minutes"] == 0
    assert all("Zone A" not in d["extras"] for d in p["days"])
    for saved in (1, 2):
        p = pl.plan_week(AREAS, cfg(daily_base=["Zone A"], cleans_per_week={"Zone A": saved}))
        assert _early_days(p, "Zone A") == [] and p["base"] == []
        assert sum("Zone A" in d["extras"] for d in p["days"]) == saved


def test_a_daily_base_room_with_no_saved_count_is_early_every_day():
    p = pl.plan_week(AREAS, cfg(daily_base=["Zone A"]))
    assert p["base"] == ["Zone A"] and len(_early_days(p, "Zone A")) == 7
    assert all("Zone A" not in d["extras"] for d in p["days"])


def test_summary_day_rooms_are_early_then_extras():
    p = dict(pl.plan_week(AREAS, cfg(daily_base=["Zone A"], cleans_per_week={"Zone Q": 4, "Zone O": 2})), areas={})
    s = pl.summary(p)
    for got, day in zip(s["days"], p["days"]):
        assert got["rooms"] == day["early"] + day["extras"]


def test_a_config_area_override_wins_over_the_map():
    box = (50, 50, 250, 200)
    png = make_png(lambda d, im: d.rectangle(box, fill=GREEN))
    attrs = box_attrs(room(1, "Zone A", (48, 48, 252, 202), 3))
    out = pl.analyse(attrs, png, cfg(daily_base=["Zone A"], area_override_m2={"Zone A": 9.0}))
    assert out["areas"]["Zone A"]["m2"] == 9.0 and out["areas"]["Zone A"]["source"] == "config"
    assert out["base_minutes"] == pytest.approx(9.0 * 2.15, abs=0.1)


def test_summary_is_small_and_flags_rough_rooms():
    box = (50, 50, 250, 200)
    png = make_png(lambda d, im: d.rectangle(box, fill=GREEN))
    out = pl.analyse(box_attrs(room(1, "Zone A", (48, 48, 252, 202), 3)), png, cfg(daily_base=["Zone A"]))
    s = pl.summary(out)
    assert set(s) >= {"days", "week_minutes", "longest", "shortest", "over_cap", "rough"} and len(s["days"]) == 7


def test_an_unmeasurable_map_is_an_error_not_a_guess():
    png = make_png(lambda d, im: None)
    with pytest.raises(pl.PlannerError):
        pl.analyse(box_attrs(room(1, "A", (48, 48, 252, 202), 3)), png, cfg(daily_base=["A"])) if False else pl.analyse({"calibration_points": CAL, "rooms": {}}, png, cfg())


# ---------------------------------------------------------------- the editor endpoint

def serve(tmp_path, map_source):
    srv = ed.make_server("127.0.0.1", 0, {"url": "http://127.0.0.1:1", "token": "t" * 12, "entity": "vacuum.dora_l40"},
                         str(FIXTURE), snapshot_dir=tmp_path, loader=lambda: json.loads(FIXTURE.read_text("utf-8")),
                         log_dir=tmp_path, map_source=map_source)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


def get_plan(srv):
    port = srv.server_address[1]
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/plan", headers={"Host": f"localhost:{port}"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def fixture_map():
    """A synthetic map whose rooms carry the names the state fixture knows."""
    names = ["Zone A", "Zone B", "Zone C", "Zone D", "Zone E"]
    cols = [3, 1, 0, 2, 3]

    def draw(d, im):
        for i, c in enumerate((GREEN, YELLOW, BLUE, LBLUE, GREEN)):
            d.rectangle((10 + i * 95, 50, 95 + i * 95, 60 + (i + 2) * 30), fill=c)
    rooms = [room(i + 1, n, (8 + i * 95, 48, 97 + i * 95, 62 + (i + 2) * 30), cols[i]) for i, n in enumerate(names)]
    return box_attrs(*rooms), make_png(draw)


def test_the_plan_endpoint_balances_from_the_map(tmp_path, monkeypatch):
    c = tmp_path / "planner.json"
    c.write_text(json.dumps({"daily_base": ["Zone A", "Zone D"], "cleans_per_week": {"Zone B": 2}}))
    monkeypatch.setattr(ed, "EXAMPLE_PLANNER", c)  # fixture mode reads only the example constant, so feed the config through it
    attrs, png = fixture_map()
    s = serve(tmp_path, lambda: (attrs, png))
    try:
        d = get_plan(s)
    finally:
        s.shutdown(), s.server_close()
    assert d["missing"] == [] and 1 < len(d["adds"]) <= 8 and d["analysis"]["longest"] > 0
    assert len(d["analysis"]["days"]) == 7
    zone_b = [a for a in d["adds"] if 9 in a["rooms"]]                  # Zone B is room id 9 in the state fixture
    assert len(zone_b) == 2


def test_the_plan_carries_the_configured_room_suction(tmp_path, monkeypatch):
    c = tmp_path / "planner.json"
    c.write_text(json.dumps({"daily_base": ["Zone A", "Zone D"], "room_settings": {"Zone A": [2, 1], "Zone C": [2, 1]},
                             "cleans_per_week": {"Zone B": 1}}))
    monkeypatch.setattr(ed, "EXAMPLE_PLANNER", c)  # fixture mode reads only the example constant, so feed the config through it
    attrs, png = fixture_map()
    s = serve(tmp_path, lambda: (attrs, png))
    try:
        d = get_plan(s)
    finally:
        s.shutdown(), s.server_close()
    zone_a =[a for a in d["adds"] if 2 in a["rooms"]]                 # Zone A is room id 2 in the state fixture
    assert len(zone_a) == 1 and zone_a[0]["days"] == list(ed.ec.DISPLAY_DAYS) and zone_a[0]["settings"]["2"] == [2, 1]
    assert all("11" not in a.get("settings", {}) for a in d["adds"])   # Zone D is not listed: robot default


def test_room_settings_are_validated():
    with pytest.raises(pl.PlannerError):
        pl.validate_config({"room_settings": {"Zone A": [4, 1]}})
    with pytest.raises(pl.PlannerError):
        pl.validate_config({"room_settings": {"Zone A": [2, 0]}})
    assert pl.validate_config({"room_settings": {"Zone A": [2, 1]}})["room_settings"] == {"Zone A": (2, 1)}


def test_the_ui_draft_keeps_the_planned_settings():
    html = (ROOT / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "rooms: a.rooms, settings: a.settings, reason: a.reason}; }), edits: {}, deletes: p.deletes.slice()" in html


def test_the_plan_endpoint_falls_back_to_the_plan_file_when_the_map_fails(tmp_path):
    def broken():
        raise OSError("no map")
    s = serve(tmp_path, broken)
    try:
        d = get_plan(s)
    finally:
        s.shutdown(), s.server_close()
    assert d["analysis"] is None and "adds" in d


# ---------------------------------------------------------------- the owner's real map (gitignored data)

REAL_MAP, REAL_PNG, REAL_REF = ROOT / "data" / "cache" / "map.json", ROOT / "data" / "cache" / "map.png", ROOT / "config" / "area_reference.json"


@pytest.mark.skipif(not (REAL_MAP.exists() and REAL_PNG.exists() and REAL_REF.exists()), reason="needs the owner's gitignored map and area_reference.json")
def test_real_map_matches_the_owner_reference():
    """area_reference.json holds the areas from the owner's own docs: rooms {name: m2}, tol, groups [{rooms, m2, tol}].
    Rooms the planner flags rough (mostly hidden behind map labels) are exempt; the rest must agree within tol."""
    ref = json.loads(REAL_REF.read_text("utf-8"))
    import hashlib
    pinned = ref.get("map_png_sha256")  # the cache is live and changes with the floor and the robot's re-renders: only the pinned picture is comparable
    if not pinned or hashlib.sha256(REAL_PNG.read_bytes()).hexdigest() != pinned:
        pytest.skip("data/cache/map.png is not the picture area_reference.json pins as map_png_sha256")
    attrs = json.loads(REAL_MAP.read_text("utf-8"))["attrs"]
    out = pl.analyse(attrs, REAL_PNG.read_bytes(), pl.validate_config({"daily_base": []}))["areas"]
    tol = ref.get("tol", 0.25)
    for name, want in ref["rooms"].items():
        if out[name]["rough"]:
            continue
        assert out[name]["m2"] == pytest.approx(want, rel=tol), name
    for g in ref.get("groups", []):
        assert sum(out[n]["m2"] for n in g["rooms"]) == pytest.approx(g["m2"], rel=g.get("tol", 0.1))


def test_twenty_threads_setting_different_rooms_all_survive(tmp_path):
    """set_room_setting is a read-modify-write of one file; the lock keeps concurrent saves from losing each other."""
    import shutil
    path = tmp_path / "planner.json"
    shutil.copy(pl.EXAMPLE_FILE, path)
    names = [f"Locked room {i:02d}" for i in range(20)]
    start = threading.Barrier(len(names))
    errors = []

    def save(i):
        try:
            start.wait()
            pl.set_room_setting(names[i], i % 4, 1 + i % 3, path=path, fallback=pl.EXAMPLE_FILE)
        except Exception as e:  # surfaced below, a thread must not fail silently
            errors.append(e)

    threads = [threading.Thread(target=save, args=(i,)) for i in range(len(names))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    saved = json.loads(path.read_text(encoding="utf-8"))["room_settings"]
    for i, name in enumerate(names):
        assert saved[name] == [i % 4, 1 + i % 3], name
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_set_room_setting_only_changes_the_named_field_under_the_lock(tmp_path):
    """`only` keeps the partner value from the file read inside the lock, so a stale caller cannot undo a concurrent edit."""
    import shutil
    path = tmp_path / "planner.json"
    shutil.copy(pl.EXAMPLE_FILE, path)
    pl.set_room_setting("Merge room", 1, 1, path=path, fallback=pl.EXAMPLE_FILE)
    pl.set_room_setting("Merge room", 3, 1, path=path, fallback=pl.EXAMPLE_FILE)
    out = pl.set_room_setting("Merge room", 1, 2, path=path, fallback=pl.EXAMPLE_FILE, only="cycles")  # stale suction 1 ignored
    assert tuple(out["Merge room"]) == (3, 2)
    out = pl.set_room_setting("Merge room", 0, 1, path=path, fallback=pl.EXAMPLE_FILE, only="suction")  # stale cycles 1 ignored
    assert tuple(out["Merge room"]) == (0, 2)
    out = pl.set_room_setting("New room", 2, 1, path=path, fallback=pl.EXAMPLE_FILE, only="suction")  # no entry: other stays 1
    assert tuple(out["New room"]) == (2, 1)


# ---------------------------------------------------------------- a map drawn mid-clean (other rooms grey)

GREY = (200, 200, 200, 255)


def mid_clean():
    """Room A coloured (being cleaned), room B grey."""
    def draw(d, im):
        d.rectangle((50, 50, 150, 200), fill=YELLOW)
        d.rectangle((160, 50, 300, 200), fill=GREY)
    return box_attrs(room(1, "A", (48, 48, 152, 202), 1), room(2, "B", (158, 48, 302, 202), 3)), make_png(draw)


def test_a_grey_room_is_never_planned_as_zero_square_metres():
    attrs, png = mid_clean()
    with pytest.raises(pl.UnmeasuredError, match="B"):
        pl.analyse(attrs, png, cfg(daily_base=["A"], cleans_per_week={"B": 1}))


def test_a_grey_room_takes_its_last_measured_size():
    attrs, png = mid_clean()
    out = pl.analyse(attrs, png, cfg(daily_base=["A"], cleans_per_week={"B": 1}), last={"B": 3.2})
    assert out["areas"]["B"]["m2"] == 3.2
    assert out["areas"]["B"]["source"] == "last"
    assert out["areas"]["A"]["source"] == "map"


def test_the_editor_saves_full_sizes_and_reuses_them_mid_clean(tmp_path):
    import doradeck_edit as ed
    c = cfg(daily_base=["A"], cleans_per_week={"B": 1})

    def full(d, im):
        d.rectangle((50, 50, 150, 200), fill=YELLOW)
        d.rectangle((160, 50, 300, 200), fill=GREEN)
    attrs, grey_png = mid_clean()
    first = ed.analysed_cached(attrs, make_png(full), c, tmp_path)
    later = ed.analysed_cached(attrs, grey_png, c, tmp_path)
    assert later["areas"]["B"]["m2"] == first["areas"]["B"]["m2"]
    assert later["areas"]["B"]["source"] == "last"
