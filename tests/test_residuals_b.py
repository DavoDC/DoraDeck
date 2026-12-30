"""Residuals B: the map's room colours and a zero calibration unit on the map path (no crash, plain JSON)."""
import io
import json
import threading
import urllib.request
from datetime import datetime, timedelta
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
PNG_HEADER = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + (900).to_bytes(4, "big") + (700).to_bytes(4, "big") + b"rest"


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


def test_a_zero_unit_camera_gives_no_rooms_and_the_planner_refuses_it(monkeypatch):
    monkeypatch.setattr(ed, "_analyse_cache", {})  # other tests fill the module-level cache: start empty here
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


@pytest.fixture
def counted_analyse(monkeypatch):
    calls = []

    def fake(attrs, png, cfg, last=None):
        calls.append(1)
        return {"areas": {}}
    monkeypatch.setattr(ed.planner, "analyse", fake)
    monkeypatch.setattr(ed, "_analyse_cache", {})  # the analyse cache is in memory only: a fresh one per test
    return calls


def test_a_png_only_change_invalidates_the_analyse_cache(counted_analyse):
    ed.analysed_cached(CAMERA, _real_png((184, 217, 141, 255)), CFG)
    ed.analysed_cached(CAMERA, _real_png((171, 199, 248, 255)), CFG)
    assert len(counted_analyse) == 2


def test_a_camera_change_invalidates_the_analyse_cache(counted_analyse):
    png = _real_png()
    ed.analysed_cached(CAMERA, png, CFG)
    moved = json.loads(json.dumps(CAMERA))
    moved["rooms"]["2"]["x1"] = 2800  # the camera's room box moved: a different map
    ed.analysed_cached(moved, png, CFG)
    assert len(counted_analyse) == 2


def test_an_identical_repeat_reuses_the_analyse_cache(counted_analyse):
    png = _real_png()
    ed.analysed_cached(CAMERA, png, CFG)
    ed.analysed_cached(CAMERA, png, CFG)
    assert len(counted_analyse) == 1


def _save_floor(cache):
    handler = SimpleNamespace(cache_dir=cache, fixture=False,
                              _maps_list=lambda: [{"key": "k1", "name": "Zone M", "active": False}])
    ed.EditHandler._floor_memory(handler, "k1", CAMERA, PNG_HEADER, None)


def test_a_corrupt_floor_cache_file_is_rewritten(tmp_path):
    cache = tmp_path / "cache"
    _save_floor(cache)
    meta = cache / "floor-zone-m.json"
    meta.write_bytes(b"\x00\xff not json {")
    _save_floor(cache)
    assert json.loads(meta.read_bytes())["attrs"] == CAMERA  # parses again, holds the camera


def test_a_deleted_floor_cache_file_is_rewritten(tmp_path):
    cache = tmp_path / "cache"
    _save_floor(cache)
    (cache / "floor-zone-m.json").unlink()
    _save_floor(cache)
    assert json.loads((cache / "floor-zone-m.json").read_bytes())["attrs"] == CAMERA


def test_a_floor_cache_with_a_future_saved_at_is_rewritten(tmp_path):
    cache = tmp_path / "cache"
    _save_floor(cache)
    meta = cache / "floor-zone-m.json"
    d = json.loads(meta.read_bytes())
    d["saved_at"] = (datetime.now() + timedelta(days=1)).isoformat(timespec="seconds")  # a clock that ran ahead
    meta.write_bytes(json.dumps(d).encode("utf-8"))
    _save_floor(cache)
    stamp = datetime.fromisoformat(json.loads(meta.read_bytes())["saved_at"])
    assert stamp <= datetime.now() + timedelta(seconds=5)  # a future stamp is replaced, not kept for ever


def test_a_floor_cache_whose_attrs_are_not_an_object_is_rewritten(tmp_path):
    cache = tmp_path / "cache"
    _save_floor(cache)
    meta = cache / "floor-zone-m.json"
    d = json.loads(meta.read_bytes())
    d["attrs"] = [1, 2, 3]  # attrs that are a list, not a camera object
    meta.write_bytes(json.dumps(d).encode("utf-8"))
    _save_floor(cache)
    assert json.loads(meta.read_bytes())["attrs"] == CAMERA


def test_a_corrupt_or_deleted_floor_picture_is_rewritten(tmp_path):
    cache = tmp_path / "cache"
    _save_floor(cache)
    (cache / "floor-zone-m.png").write_bytes(b"garbage")
    _save_floor(cache)
    assert (cache / "floor-zone-m.png").read_bytes() == PNG_HEADER
    (cache / "floor-zone-m.png").unlink()
    _save_floor(cache)
    assert (cache / "floor-zone-m.png").read_bytes() == PNG_HEADER


def test_the_table_keeps_saved_settings_when_rooms_cannot_be_measured(tmp_path, monkeypatch):
    name = next(iter(CAMERA["rooms"].values()))["name"]
    cfg = dict(CFG, daily_base=[name], cleans_per_week={}, room_settings={name: (2, 1)})

    def grey(*a, **k):
        raise ed.planner.UnmeasuredError("grey")
    monkeypatch.setattr(ed, "analysed_cached", grey)
    monkeypatch.setattr(ed.EditHandler, "_planner_config", lambda self: cfg)
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=object(), snapshot_dir=tmp_path, log_dir=tmp_path,
                         map_source=lambda: (CAMERA, _real_png()),
                         maps_source=lambda: [{"key": "current", "name": "MapA", "active": True}],
                         saved_source=None, cache_dir=tmp_path / "cache")
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/api/map", headers={"Host": f"localhost:{srv.server_address[1]}"})
        with urllib.request.urlopen(req, timeout=5) as r:
            row = next(x for x in json.loads(r.read())["table"] if x["name"] == name)
        assert row["daily"] is True and row["weekly"] == 7 and row["cycles"] == 1 and row["m2"] is None
    finally:
        srv.shutdown()
        srv.server_close()


def test_grey_rooms_take_their_size_from_the_saved_copy_of_the_floor(tmp_path, monkeypatch):
    def fake(attrs, png, cfg, last=None):
        if not last:
            raise ed.planner.UnmeasuredError("grey")
        return {"areas": {n: {"m2": v, "source": "last"} for n, v in last.items()}}
    name = next(iter(CAMERA["rooms"].values()))["name"]
    monkeypatch.setattr(ed.planner, "analyse", fake)
    monkeypatch.setattr(ed.planner, "measure_areas", lambda a, p: {name: {"m2": 5.0, "bbox_m2": 6.0}})
    monkeypatch.setattr(ed, "_analyse_cache", {})
    handler = SimpleNamespace(cache_dir=tmp_path, fixture=False, saved_source=lambda k: (CAMERA, _real_png()),
                              settings={"entity": "vacuum.bot"}, states_source=lambda: [{"entity_id": "camera.bot_map"}, {"entity_id": "camera.bot_map_1"}])
    handler._seed_sizes = lambda cam, folder: ed.EditHandler._seed_sizes(handler, cam, folder)
    got = ed.EditHandler._analysed(handler, CAMERA, _real_png(), CFG)
    assert got["areas"][name]["m2"] == 5.0
