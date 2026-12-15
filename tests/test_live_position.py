"""The robot and dock land on the baked discs in the real map, cleaning and docked, through the server's own steps.

Values are the real calibration of the L40's map (the image is rotated: robot x runs down the image, robot y across it)
and real positions read from the camera; the PNG is synthetic with its grey robot disc and green dock disc painted where
the integration paints them. Hand-computed expectation: px = 366 + y/1000*80, py = 570 + x/1000*80.
"""
import io

import numpy as np
from PIL import Image

import edit_core as ec

CAL = [{"vacuum": {"x": 0, "y": 0}, "map": {"x": 366, "y": 570}},
       {"vacuum": {"x": 1000, "y": 0}, "map": {"x": 366, "y": 650}},
       {"vacuum": {"x": 0, "y": 1000}, "map": {"x": 446, "y": 570}}]
ROOM = {"1": {"x0": -2400, "y0": 5800, "x1": -200, "y1": 6950, "room_id": 1, "name": "Room 1", "visibility": "Visible"}}
GREY, GREEN, FLOOR = (117, 117, 117, 255), (151, 255, 202, 255), (249, 224, 125, 255)


def cam(**extra):
    return dict({"calibration_points": CAL, "rooms": ROOM}, **extra)


def png_with(discs, size=(1012, 1280)):
    a = np.zeros((size[1], size[0], 4), np.uint8)
    a[100:1200, 50:size[0] - 50] = FLOOR  # the drawn map; the rest is empty border
    yy, xx = np.mgrid[0: size[1], 0: size[0]]
    for x, y, r, col in discs:
        a[(xx - x) ** 2 + (yy - y) ** 2 <= r * r] = col
    buf = io.BytesIO()
    Image.fromarray(a, "RGBA").save(buf, "PNG")
    return buf.getvalue()


def page_xy(calib, v):
    """editor_ui.html liveXY, in python."""
    return (calib["o"][0] + v["x"] / calib["s"][0] * calib["a"][0] + v["y"] / calib["s"][1] * calib["b"][0],
            calib["o"][1] + v["x"] / calib["s"][0] * calib["a"][1] + v["y"] / calib["s"][1] * calib["b"][1])


def served(c, png):
    layout = ec.map_layout(c)
    out, shown = ec.crop_map(ec.erase_discs(png, ec.map_icon_discs(layout)), layout)
    return out, shown, layout


def test_cleaning_robot_lands_on_its_disc_and_the_disc_is_erased():
    vac = {"x": -4524, "y": 2276, "a": 77}  # robot away from the dock, charger not reported
    c = cam(vacuum_position=vac)
    png = png_with([(548, 208, 27, GREY)])
    out, shown, layout = served(c, png)
    assert (layout["robot"]["x"], layout["robot"]["y"]) == (548, 208)
    # the page transform on the cropped calibration equals the cropped robot, and is the disc centre shifted by the crop
    x0, y0 = 548 - shown["robot"]["x"], 208 - shown["robot"]["y"]
    px, py = page_xy(shown["calib"], vac)
    assert abs(px - shown["robot"]["x"]) < 1 and abs(py - shown["robot"]["y"]) < 1
    assert abs((px + x0) - 548) < 1 and abs((py + y0) - 208) < 1
    img = np.asarray(Image.open(io.BytesIO(out)).convert("RGBA")).astype(int)
    assert not (img == np.array(GREY)).all(axis=2).any(), "the baked grey disc is still in the served image"
    assert img.shape[1] < 1012 and img.shape[0] < 1280  # cropped, and the marker is inside what is drawn
    assert 0 <= px <= img.shape[1] and 0 <= py <= img.shape[0]


def test_docked_robot_and_dock_share_one_spot_and_both_discs_go():
    pos = {"x": -2000, "y": 8000}
    c = cam(vacuum_position=dict(pos, a=187), charger_position=dict(pos, a=187))
    layout = ec.map_layout(c)
    assert ({"x": layout["robot"]["x"], "y": layout["robot"]["y"]}, layout["charger"]) == ({"x": 1006, "y": 410}, {"x": 1006, "y": 410})
    png = png_with([(1006, 410, 27, GREY), (1006, 410, 26, GREEN)], size=(1100, 1280))
    out, shown, _ = served(c, png)
    for key, v in (("robot", c["vacuum_position"]), ("charger", c["charger_position"])):
        px, py = page_xy(shown["calib"], v)
        assert abs(px - shown[key]["x"]) < 1 and abs(py - shown[key]["y"]) < 1
    img = np.asarray(Image.open(io.BytesIO(out)).convert("RGBA")).astype(int)
    assert not (img == np.array(GREY)).all(axis=2).any()


def test_disc_radius_follows_the_map_scale():
    far = [dict(p, map={"x": (p["map"]["x"] - 366) * 2 + 366, "y": (p["map"]["y"] - 570) * 2 + 570}) for p in CAL]
    layout = ec.map_layout(dict(cam(vacuum_position={"x": 0, "y": 0}), calibration_points=far))
    (_, _, r), = ec.map_icon_discs(layout)
    assert r == 58  # twice the measured 29 px at 80 px per 1000 units


def test_no_baked_disc_means_nothing_is_painted():
    """The camera no longer bakes the robot icon: a hatched, mixed region at the robot's position must stay as it is (a fake disc was gouged there)."""
    a = np.zeros((300, 300, 4), np.uint8)
    a[...] = (200, 200, 200, 255)
    a[::2, ::2] = (172, 172, 172, 255)  # the hatched floor
    a[:, 150:] = (184, 227, 255, 255)   # a room edge through the robot's spot
    buf = io.BytesIO()
    Image.fromarray(a, "RGBA").save(buf, "PNG")
    png = buf.getvalue()
    assert ec.erase_discs(png, [(150, 150, 29)]) == png
