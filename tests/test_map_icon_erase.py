"""The robot integration bakes a grey robot disc (with "z z") and a green dock disc into the map PNG.

The server erases both before the page draws its own icons: a disc of the measured radius plus 2 px is filled with the
median colour of the ring just outside it, and nothing outside that disc changes.
"""
import io

import numpy as np
from PIL import Image

import edit_core as ec

FLOOR_A, FLOOR_B, GREY = (213, 220, 224, 255), (170, 190, 220, 255), (117, 117, 117, 255)


def floor_png(size=(200, 160), discs=((60, 50, 24, GREY),)):
    """Two colour floor (left half A, right half B) with baked discs (x, y, r, colour)."""
    a = np.zeros((size[1], size[0], 4), np.uint8)
    a[:, : size[0] // 2] = FLOOR_A
    a[:, size[0] // 2:] = FLOOR_B
    yy, xx = np.mgrid[0: size[1], 0: size[0]]
    for x, y, r, col in discs:
        a[(xx - x) ** 2 + (yy - y) ** 2 <= r * r] = col
    buf = io.BytesIO()
    Image.fromarray(a, "RGBA").save(buf, "PNG")
    return buf.getvalue()


def pixels(png):
    return np.asarray(Image.open(io.BytesIO(png)).convert("RGBA")).astype(int)


def test_disc_is_gone_and_outside_is_byte_identical():
    png = floor_png()
    out = ec.erase_discs(png, [(60, 50, 24)])
    before, after = pixels(png), pixels(out)
    yy, xx = np.mgrid[0: before.shape[0], 0: before.shape[1]]
    inside = (xx - 60) ** 2 + (yy - 50) ** 2 <= 26 ** 2
    assert not (after[inside] == np.array(GREY)).all(axis=1).any(), "grey disc pixels remain"
    assert (after[~inside] == before[~inside]).all(), "pixels outside the disc plus 2 px changed"
    fill = {tuple(p) for p in after[inside]}
    assert fill <= {FLOOR_A, FLOOR_B}, "the fill is the floor's median colour, not a blend"


def test_position_outside_the_image_does_not_crash_and_changes_nothing():
    png = floor_png()
    assert pixels(ec.erase_discs(png, [(-500, 900, 24), (60, 50, 0)])).tolist() == pixels(png).tolist()


def test_not_a_png_is_returned_unchanged():
    assert ec.erase_discs(b"not a png", [(1, 1, 5)]) == b"not a png"


def test_disc_touching_the_image_edge_is_erased_without_error():
    png = floor_png(discs=((3, 3, 24, GREY),))
    out = pixels(ec.erase_discs(png, [(3, 3, 24)]))
    assert not (out == np.array(GREY)).all(axis=2).any()


CAM = {"calibration_points": [{"vacuum": {"x": 0, "y": 0}, "map": {"x": 20, "y": 20}},
                              {"vacuum": {"x": 1000, "y": 0}, "map": {"x": 20, "y": 100}},
                              {"vacuum": {"x": 0, "y": 1000}, "map": {"x": 100, "y": 20}}],
       "rooms": {}, "vacuum_position": {"x": 500, "y": 250}, "charger_position": {"x": 100, "y": 900}}


def test_layout_has_robot_charger_and_scale():
    lay = ec.map_layout(CAM)
    assert lay["robot"] == {"x": 40, "y": 60}
    assert lay["charger"] == {"x": 92, "y": 28}
    assert abs(lay["unit_px"] - 0.08) < 1e-9


def test_icon_discs_follow_the_layout_and_skip_missing_positions():
    lay = ec.map_layout(CAM)
    discs = ec.map_icon_discs(lay)
    assert [(d[0], d[1]) for d in discs] == [(40, 60), (92, 28)]
    assert all(d[2] >= 20 for d in discs)
    assert ec.map_icon_discs({"rooms": []}) == []
    assert len(ec.map_icon_discs(dict(lay, charger=None))) == 1


def test_crop_moves_the_charger_with_the_crop():
    png = floor_png(size=(300, 240), discs=((60, 50, 6, GREY),))
    # a map with content only in a corner is cropped; the charger point must shift like the robot
    lay = {"rooms": [{"id": 1, "x": 100, "y": 100, "w": 50, "h": 50}], "robot": {"x": 110, "y": 110},
           "charger": {"x": 120, "y": 130}, "unit_px": 0.08}
    a = np.zeros((240, 300, 4), np.uint8)
    a[:] = (0, 0, 0, 0)
    a[100:150, 100:150] = FLOOR_A
    buf = io.BytesIO()
    Image.fromarray(a, "RGBA").save(buf, "PNG")
    _, moved = ec.crop_map(buf.getvalue(), lay)
    dx = lay["robot"]["x"] - moved["robot"]["x"]
    assert dx > 0 and moved["charger"] == {"x": 120 - dx, "y": 130 - (lay["robot"]["y"] - moved["robot"]["y"])}
    assert moved["unit_px"] == 0.08
