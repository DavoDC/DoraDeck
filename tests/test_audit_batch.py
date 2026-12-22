"""Audit batch: one red test per fix (edit_core, planner, atomic_io, launcher). Synthetic data only."""
import io
import json
import subprocess

import pytest
from PIL import Image, ImageDraw

import atomic_io
import edit_core as ec
import launcher
import planner as pl

ATTRS = {
    "selected_map_id": 1,
    "rooms": {"M": [{"id": 2, "name": "Zone A"}, {"id": 11, "name": "Zone D"}]},
    "schedule": [],
}

YELLOW = (249, 224, 125, 255)
CAL = [{"vacuum": {"x": 0, "y": 0}, "map": {"x": 20, "y": 20}},
       {"vacuum": {"x": 1000, "y": 0}, "map": {"x": 20, "y": 100}},
       {"vacuum": {"x": 0, "y": 1000}, "map": {"x": 100, "y": 20}}]


def _units(px_x, px_y):
    return (px_y - 20) / 0.08, (px_x - 20) / 0.08


def _room(rid, name, box, ci):
    (vx0, vy0), (vx1, vy1) = _units(box[0], box[1]), _units(box[2], box[3])
    cx, cy = _units((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    return {"room_id": rid, "name": name, "x0": vx0, "y0": vy0, "x1": vx1, "y1": vy1, "x": cx, "y": cy,
            "color_index": ci, "visibility": "Visible"}


def _png(draw_fn, size=(500, 400)):
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    draw_fn(ImageDraw.Draw(im, "RGBA"), im)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


# ---- 1. edit_core.preview must return error rows, never raise, on non-dict draft entries

def test_preview_refuses_a_settings_value_that_is_a_list_not_a_dict():
    adds = [{"days": ["Mon"], "time": "13:00", "rooms": [2], "settings": [[1, 2]]}]
    r = ec.preview(ATTRS, adds, [])
    assert r["ok"] is False and r["errors"]


def test_preview_refuses_an_add_that_is_not_a_dict():
    r = ec.preview(ATTRS, ["13:00"], [])
    assert r["ok"] is False and r["errors"]


def test_preview_refuses_an_edit_that_is_not_a_dict():
    r = ec.preview(ATTRS, [], [], edits=["5"])
    assert r["ok"] is False and r["errors"]


# ---- 2. planner room_settings must be a [suction, cycles] pair, or PlannerError

@pytest.mark.parametrize("bad", [[2], "12", [2, 1, 1]])
def test_validate_config_refuses_a_room_setting_that_is_not_a_pair(bad):
    with pytest.raises(pl.PlannerError):
        pl.validate_config({"room_settings": {"Zone A": bad}})


# ---- 3. planner daily_base and skip_rooms must be lists, not strings split into characters

@pytest.mark.parametrize("key", ["daily_base", "skip_rooms"])
def test_validate_config_refuses_a_room_list_given_as_a_string(key):
    with pytest.raises(pl.PlannerError):
        pl.validate_config({key: "Zone A"})


# ---- 4. set_room_setting with only= reads the partner from the file when it is None

def test_set_room_setting_only_suction_keeps_the_saved_cycles(tmp_path):
    f = tmp_path / "planner.json"
    f.write_text(json.dumps({"room_settings": {"Zone L": [1, 3]}}), encoding="utf-8")
    out = pl.set_room_setting("Zone L", 2, None, path=f, only="suction")
    assert out["Zone L"] == (2, 3)
    assert json.loads(f.read_text(encoding="utf-8"))["room_settings"]["Zone L"] == [2, 3]


def test_set_room_setting_only_cycles_keeps_the_saved_suction(tmp_path):
    f = tmp_path / "planner.json"
    f.write_text(json.dumps({"room_settings": {"Zone L": [3, 1]}}), encoding="utf-8")
    out = pl.set_room_setting("Zone L", None, 2, path=f, only="cycles")
    assert out["Zone L"] == (3, 2)


# ---- 5. atomic_io keeps the original error when the temp cleanup also fails

def test_original_error_survives_a_failed_temp_cleanup(tmp_path, monkeypatch):
    target = tmp_path / "planner.json"
    target.write_text("old", encoding="utf-8")

    def locked(src, dst):
        raise PermissionError(13, "target locked for good")

    def temp_locked(path):
        raise PermissionError(13, "temp locked too")

    monkeypatch.setattr(atomic_io.os, "replace", locked)
    monkeypatch.setattr(atomic_io.os, "remove", temp_locked)
    monkeypatch.setattr(atomic_io.time, "sleep", lambda s: None)
    with pytest.raises(PermissionError, match="target locked for good"):
        atomic_io.atomic_write(target, "new")


# ---- 6. launcher.port_owner treats a failing netstat as no listener

@pytest.mark.parametrize("exc", [subprocess.TimeoutExpired(["netstat"], 15), FileNotFoundError("netstat")])
def test_port_owner_returns_empty_when_netstat_fails(monkeypatch, exc):
    def boom(*a, **k):
        raise exc
    monkeypatch.setattr(launcher.subprocess, "run", boom)
    assert launcher.port_owner(8765, cmdline_of=lambda pid: None) == []


# ---- 7. planner.measure_areas skips a map room with no name instead of raising KeyError

def test_a_map_room_without_a_name_is_skipped_not_fatal():
    named = _room(1, "Zone A", (40, 40, 180, 180), 1)
    nameless = _room(2, "x", (220, 40, 360, 180), 1)
    del nameless["name"]
    attrs = {"calibration_points": CAL, "rooms": {"1": named, "2": nameless}}
    png = _png(lambda d, im: d.rectangle((20, 20, 380, 200), fill=YELLOW))
    out = pl.measure_areas(attrs, png)
    assert list(out) == ["Zone A"]
