"""The history table's Blocked rooms column shows real room names, not 'Room N' (synthetic names here).

blockedText(list, floor) in src/editor_ui.html is extracted and run in node, with roomName() beside it.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "src" / "editor_ui.html").read_text(encoding="utf-8")


def js_function(name):
    m = re.search(r"function " + name + r"\(.*?\n\}\n", HTML, re.S)
    assert m, name + " is missing from editor_ui.html"
    return m.group(0)


def run_blocked(tmp_path, cases):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    script = tmp_path / "blocked.js"
    script.write_text(
        "var S = {data: {floor_names: {'Upper': {5: 'Study Sample', 12: 'Kitchen Sample'},"
        " 'Lower': {12: 'Hall Sample'}}, rooms: [{id: 7, name: 'Garden Sample'}]}, mapNames: {}};\n"
        + js_function("roomName") + js_function("blockedText")
        + "\nJSON.parse(process.argv[2]).forEach(function (c) { console.log(blockedText(c[0], c[1])); });\n",
        encoding="utf-8")
    res = subprocess.run([node, str(script), json.dumps(cases)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    return res.stdout.rstrip("\n").split("\n")


def test_blocked_rooms_show_their_real_names(tmp_path):
    out = run_blocked(tmp_path, [[["Room 12: blocked by door", "Room 5: detected Door"], "Upper"]])
    assert out == ["Kitchen Sample (door), Study Sample (door)"]


def test_the_row_floor_picks_the_room_when_ids_repeat(tmp_path):
    out = run_blocked(tmp_path, [[["Room 12: cliff"], "Lower"], [["Room 12: cliff"], "Upper"]])
    assert out == ["Hall Sample (cliff)", "Kitchen Sample (cliff)"]


def test_a_room_with_no_known_name_stays_room_n(tmp_path):
    out = run_blocked(tmp_path, [[["Room 99: door"], "Upper"], [["Room 99: door"], None]])
    assert out == ["Room 99 (door)", "Room 99 (door)"]


def test_a_name_known_from_the_rooms_list_is_used_without_a_floor(tmp_path):
    out = run_blocked(tmp_path, [[["Room 7: stuck"], None]])
    assert out == ["Garden Sample (stuck)"]


def test_an_unrecognised_entry_passes_through_unchanged(tmp_path):
    out = run_blocked(tmp_path, [[["something odd"], "Upper"]])
    assert out == ["something odd"]


def test_the_history_row_passes_its_floor_to_blockedText():
    m = re.search(r"var note = blockedText\(r\.blocked, r\.floor\);", HTML)
    assert m, "the history row must build its Blocked rooms text with blockedText(r.blocked, r.floor)"
    assert "'Room ' + m[1]" not in HTML
