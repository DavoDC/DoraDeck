"""planner: degenerate input is a PlannerError, never a crash (ZeroDivisionError, TypeError) or a silent substitute value."""
import json

import numpy as np
import pytest
from PIL import Image

import edit_core as ec
import planner as pl


def cal(origin, px, py, vx=(1000, 0), vy=(0, 1000)):
    """Three calibration points: origin, x axis point, y axis point (map px and vacuum units)."""
    return [{"vacuum": {"x": 0, "y": 0}, "map": {"x": origin[0], "y": origin[1]}},
            {"vacuum": {"x": vx[0], "y": vx[1]}, "map": {"x": px[0], "y": px[1]}},
            {"vacuum": {"x": vy[0], "y": vy[1]}, "map": {"x": py[0], "y": py[1]}}]


def test_a_zero_cross_product_calibration_is_a_planner_error():
    # both axis vectors lie on one line (cross product 0): no pixel area can be derived
    attrs = {"calibration_points": cal((0, 0), (1, 0), (2, 0))}
    with pytest.raises(pl.PlannerError):
        pl.px_area_m2(attrs)


def test_a_zero_vacuum_x_is_refused_not_replaced_by_1000():
    # vacuum x = 0 on the x-axis point must not silently become 1000 units
    attrs = {"calibration_points": cal((20, 20), (100, 20), (20, 100), vx=(0, 0))}
    with pytest.raises(pl.PlannerError):
        pl.px_area_m2(attrs)


def test_map_layout_zero_vacuum_x_is_not_scaled_by_1000():
    # edit_core.map_layout never raises (its callers do not catch), so a degenerate calibration gives no rooms
    cam = {"calibration_points": cal((20, 20), (100, 20), (20, 100), vx=(0, 0)),
           "rooms": {"1": {"room_id": 1, "name": "A", "x0": 0, "y0": 0, "x1": 1000, "y1": 1000,
                           "color_index": 3, "visibility": "Visible"}}}
    assert ec.map_layout(cam) == {"rooms": []}


def test_a_null_min_per_m2_is_a_planner_error_not_a_type_error():
    with pytest.raises(pl.PlannerError):
        pl.validate_config({"min_per_m2": None})


@pytest.mark.parametrize("exc", [TypeError("bad value"), ZeroDivisionError("zero")])
def test_main_reports_type_and_zero_division_errors_as_failure(tmp_path, monkeypatch, exc):
    (tmp_path / "map.json").write_text(json.dumps({"attrs": {}}), encoding="utf-8")
    (tmp_path / "map.png").write_bytes(b"not-used")

    def boom(*a, **k):
        raise exc
    monkeypatch.setattr(pl, "load_config", boom)
    assert pl.main(["areas", "--cache", str(tmp_path)]) == 1


def test_pair_ok_accepts_a_matching_or_hashless_json_and_refuses_a_mismatch():
    png = b"picture"
    assert pl.pair_ok({"attrs": {}}, png)  # written before the hash: still loads
    assert pl.pair_ok({"attrs": {}, "png_sha256": pl.png_sha256(png)}, png)
    assert not pl.pair_ok({"attrs": {}, "png_sha256": pl.png_sha256(b"other")}, png)


def test_main_refuses_a_map_json_from_another_picture_before_reading_config(tmp_path, monkeypatch):
    (tmp_path / "map.json").write_text(json.dumps({"attrs": {}, "png_sha256": pl.png_sha256(b"old")}), encoding="utf-8")
    (tmp_path / "map.png").write_bytes(b"new")

    def reached(*a, **k):
        raise RuntimeError("config read: the pair check was skipped")
    monkeypatch.setattr(pl, "load_config", reached)
    assert pl.main(["areas", "--cache", str(tmp_path)]) == 1


def test_hue_211_76_degrees_is_classified_as_light_blue():
    # PIL hue byte 150 = 211.76 deg, which fell between light blue (<=211) and blue (>=212): classed as not floor
    px = np.asarray(Image.new("HSV", (1, 1), (150, 255, 255)).convert("RGBA"))
    out = pl._classify(px)
    assert out[0, 0] == 3   # 1 + index 2 of HUE_CLASSES = lightblue


BAD_PLANNER_FILES = {
    "empty": "",
    "truncated": '{"min_per_m2": 2.1, "room_settings": {"A": [1,',
    "top_list": "[1, 2]",
    "top_string": '"planner"',
    "top_number": "42",
    "room_settings_list": '{"room_settings": [["A", 1, 1]]}',
    "room_settings_string": '{"room_settings": "AB"}',
    "room_settings_number": '{"room_settings": 7}',
    "weekly_list": '{"cleans_per_week": ["A"]}',
    "weekly_string": '{"cleans_per_week": "AB"}',
    "weekly_number": '{"cleans_per_week": 3}',
}

PLANNER_OPS = {
    "load": lambda p: pl.load_config(path=p),
    "set_room_setting": lambda p: pl.set_room_setting("A", 1, 1, path=p),
    "set_room_setting_suction_only": lambda p: pl.set_room_setting("A", 2, None, path=p, only="suction"),
    "set_weekly": lambda p: pl.set_weekly("A", 2, path=p),
}


@pytest.mark.parametrize("op", list(PLANNER_OPS))
@pytest.mark.parametrize("kind", list(BAD_PLANNER_FILES))
def test_wrong_shape_planner_file_is_a_planner_error_and_never_overwritten(tmp_path, op, kind):
    p = tmp_path / "planner.json"
    p.write_text(BAD_PLANNER_FILES[kind], encoding="utf-8")
    before = p.read_bytes()
    with pytest.raises(pl.PlannerError):
        PLANNER_OPS[op](p)
    assert p.read_bytes() == before
