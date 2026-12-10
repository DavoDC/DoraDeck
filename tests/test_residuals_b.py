"""Residuals B: the map's room colours and a zero calibration unit on the map path (no crash, plain JSON)."""
import io
import json
import threading
import urllib.request
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

import doradeck_edit as ed
import edit_core as ec
import planner as pl

SETTINGS = {"url": "http://127.0.0.1:1", "token": "test-token-XYZ-123", "entity": "vacuum.dora_l40"}
# the four real room colours, as tests/test_planner.py line 18 draws them, with the class each must classify as
ROOM_COLOURS = {
    "yellow": (249, 224, 125, 255),
    "green": (184, 217, 141, 255),
    "blue": (171, 199, 248, 255),
    "lightblue": (184, 227, 255, 255),
}
CAMERA = {"calibration_points": [{"vacuum": {"x": 0, "y": 0}, "map": {"x": 454, "y": 898}},
                                 {"vacuum": {"x": 1000, "y": 0}, "map": {"x": 454, "y": 978}},
                                 {"vacuum": {"x": 0, "y": 1000}, "map": {"x": 534, "y": 898}}],
          "rooms": {"2": {"room_id": 2, "name": "Zone A", "x0": -700, "y0": 3650, "x1": 2700, "y1": 6500,
                          "color_index": 3, "visibility": "Visible"}}}
CFG = {"area_override_m2": {}, "room_settings": {}, "cleans_per_week": {}, "daily_base": []}


def _zero_unit_camera():
    cam = json.loads(json.dumps(CAMERA))
    cam["calibration_points"][1]["vacuum"]["x"] = 0  # the x-axis point has a zero vacuum unit
    return cam


def _real_png(colour=(184, 217, 141, 255)):
    im = Image.new("RGBA", (200, 160), (0, 0, 0, 0))
    for x in range(40, 160):
        for y in range(40, 120):
            im.putpixel((x, y), colour)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _hue_class(rgba):
    """The class name planner._classify gives a 1x1 picture of this colour, or None when it is not floor."""
    out = pl._classify(np.array([[rgba]], dtype=np.uint8))[0, 0]
    return None if out == 0 else pl.HUE_CLASSES[out - 1][0]


@pytest.mark.parametrize("name", sorted(ROOM_COLOURS))
def test_each_real_room_colour_classifies_as_itself(name):
    # yellow is hue ~48, green ~86, blue ~218, light blue ~204 degrees: none sits in the 65-66 or 150-185 gaps
    assert _hue_class(ROOM_COLOURS[name]) == name


def test_a_zero_unit_camera_gives_no_rooms_and_the_planner_refuses_it():
    cam = _zero_unit_camera()
    assert ec.map_layout(cam)["rooms"] == []  # no scale: no boxes, never a guessed unit
    with pytest.raises(pl.PlannerError):
        ed.analysed_cached(cam, _real_png(), CFG)
    assert ed._analyse_cache == {}  # a failed analysis is never stored


def test_a_zero_unit_camera_on_the_map_path_answers_json_not_500(tmp_path):
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=SimpleNamespace(ENABLED=False, read=lambda: None),
                         snapshot_dir=tmp_path, loader=lambda: {}, log_dir=tmp_path,
                         map_source=lambda: (_zero_unit_camera(), _real_png()),
                         maps_source=lambda: [{"key": "current", "name": "MapA", "active": True}],
                         saved_source=None, cache_dir=tmp_path / "cache")
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    port = srv.server_address[1]
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/map", headers={"Host": f"localhost:{port}"})
        with urllib.request.urlopen(req, timeout=5) as r:
            assert r.status == 200
            body = json.loads(r.read())  # a plain JSON answer, not a traceback page
        assert body["available"] is True and body["rooms"] == []
        assert isinstance(body["table"], list)  # the PlannerError is caught in _map; the table falls back to the camera alone
    finally:
        srv.shutdown()
        srv.server_close()
