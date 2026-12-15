"""Live robot marker on the Map tab: static asserts on src/editor_ui.html, and the calibration the page needs in /api/map.

The page converts /api/live robot units to image pixels with the calibration that /api/map now exposes as `calib`.
"""
import io
import re
from pathlib import Path

import edit_core as ec

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "src" / "editor_ui.html").read_text(encoding="utf-8")
CAM = {"calibration_points": [{"vacuum": {"x": 0, "y": 0}, "map": {"x": 20, "y": 20}},
                              {"vacuum": {"x": 1000, "y": 0}, "map": {"x": 20, "y": 100}},
                              {"vacuum": {"x": 0, "y": 1000}, "map": {"x": 100, "y": 20}}],
       "rooms": {}, "vacuum_position": {"x": 500, "y": 250}}


def css_rule(selector):
    m = re.search(re.escape(selector) + r"\{([^}]*)\}", HTML)
    assert m, selector + " has no CSS rule"
    return m.group(1)


def test_poll_uses_api_live():
    assert "'/api/live'" in HTML


def test_poll_gated_on_document_visibility():
    assert re.search(r"document\.(hidden|visibilityState)", HTML)
    assert "visibilitychange" in HTML


def test_poll_intervals_and_backoff_are_the_spec_values():
    for ms in ("2000", "15000", "30000"):
        assert re.search(r"\b" + ms + r"\b", HTML), ms + " ms interval missing"


def test_marker_is_a_true_scale_white_robot_svg_with_a_visible_floor():
    assert "robotdot" in HTML
    rule = css_rule(".robotdot")
    m = re.search(r"min-width:(\d+)px", rule)
    assert m and 8 <= int(m.group(1)) <= 20, "the marker needs a min-width of about 10 px so it stays visible"
    assert "max-width" in rule
    assert "robotSvg(" in HTML and "'lidar'" in HTML and "#fff" in HTML.lower()
    assert "350 * LIVE.unit" in HTML, "the robot is drawn at true scale from the map's px per unit"


def test_dock_icon_is_a_green_disc_with_a_white_bolt():
    assert "dockicon" in HTML and "dockSvg()" in HTML
    assert "#22c55e" in HTML and "'bolt'" in HTML and "'dockdisc'" in HTML
    assert re.search(r"width:18px", css_rule(".dockicon"))


def test_trail_is_a_white_polyline_capped_at_90_points():
    assert "polyline" in HTML
    assert re.search(r"TRAIL_MAX\s*=\s*90\b", HTML)
    assert "robottrail" in HTML


def test_pill_only_for_active_states():
    for state in ("cleaning", "returning", "paused"):
        assert "'" + state + "'" in HTML, state


def test_map_layout_exposes_calibration_that_reproduces_the_robot_pixel():
    layout = ec.map_layout(CAM)
    cal = layout["calib"]
    assert set(cal) == {"o", "a", "b", "s"}
    vx, vy = CAM["vacuum_position"]["x"], CAM["vacuum_position"]["y"]
    sx, sy = cal["s"]
    x = cal["o"][0] + vx / sx * cal["a"][0] + vy / sy * cal["b"][0]
    y = cal["o"][1] + vx / sx * cal["a"][1] + vy / sy * cal["b"][1]
    assert abs(x - layout["robot"]["x"]) <= 0.5 and abs(y - layout["robot"]["y"]) <= 0.5


def test_crop_moves_the_calibration_origin_with_the_robot():
    from PIL import Image
    im = Image.new("RGBA", (300, 240), (213, 220, 224, 255))
    im.paste((171, 199, 248, 255), (30, 30, 150, 120))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    layout = {"rooms": [], "robot": {"x": 100, "y": 80},
              "calib": {"o": [20, 20], "a": [0, 80], "b": [80, 0], "s": [1000, 1000]}}
    _, moved = ec.crop_map(buf.getvalue(), layout)
    dx = layout["robot"]["x"] - moved["robot"]["x"]
    dy = layout["robot"]["y"] - moved["robot"]["y"]
    assert dx > 0 and dy > 0, "the crop did not move anything, so the test proves nothing"
    assert moved["calib"]["o"] == [20 - dx, 20 - dy]
    assert moved["calib"]["a"] == [0, 80] and moved["calib"]["s"] == [1000, 1000]


def test_robot_glides_polls_fast_and_stays_above_labels():
    assert "requestAnimationFrame" in HTML and "function liveGlide" in HTML and "robotdir" in HTML
    assert "LIVE_FAST = 2000" in HTML
    assert int(re.search(r"z-index:(\d+)", css_rule(".robotdot")).group(1)) > 5
    assert int(re.search(r"z-index:(\d+)", css_rule(".robottrail")).group(1)) < int(re.search(r"z-index:(\d+)", css_rule(".robotdot")).group(1))  # the path lies under the translucent labels, the robot over them
    assert "j.trail" in HTML  # the run's path comes from the server, so a reload keeps it
    assert "LIVE_READ_TTL = 1" in (ROOT / "src" / "doradeck_edit.py").read_text(encoding="utf-8")


def test_label_hover_and_selected_stay_readable_over_the_map():
    assert ".mapwrap.own .room:not(:disabled) .tag:hover" in HTML  # one clear hover state: ring turns to the signal colour
    sel = css_rule(".mapwrap.own .room[aria-pressed=true] .tag")
    assert "color-mix" in sel or "rgba" in sel  # selected stays translucent so the path under it still reads


def test_puck_turns_with_the_motion_vector_not_the_jittery_reported_angle():
    assert "md != null ? md + 90 : liveHeading(" in HTML  # reported angle is only the fallback when the robot is not moving
    assert "DIR_MIN" in HTML  # tiny moves never flip the direction


def test_map_reload_redraws_the_marker_on_top_of_the_labels():
    assert "liveAttach(" in HTML and "liveDraw();" in HTML.split("function liveAttach(")[1].split("}")[0]  # every map render redraws robot and dock
    z = lambda sel: int(re.search(r"z-index:(\d+)", css_rule(sel)).group(1))
    assert z(".robotdot") > z(".mapwrap.own .room .tag")  # label chips can never cover the robot


def test_pill_fades_while_the_robot_is_over_it():
    assert ".livepill.dim{" in HTML  # the robot marker used to hide the TIME figure when it passed the top-left corner
    mv = HTML.split("function liveMove(")[1].split("\nfunction liveFrame")[0]
    assert "livePillClear(" in mv and "livePillClear(wrap);" in HTML.split("function liveDraw(")[1]
