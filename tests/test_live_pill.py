"""Live progress pill on the Map tab: readable, steady CSS and a monotonic area figure.

The smoothing lives in a pure JS function (liveSmoothArea) in src/editor_ui.html; it is extracted and run in node.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "src" / "editor_ui.html").read_text(encoding="utf-8")


def css_rule(selector):
    m = re.search(re.escape(selector) + r"\{([^}]*)\}", HTML)
    assert m, selector + " has no CSS rule"
    return m.group(1)


def js_function(name):
    m = re.search(r"function " + name + r"\(.*?\n\}\n", HTML, re.S)
    assert m, name + " is missing from editor_ui.html"
    return m.group(0)


def run_js(calls, tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    script = tmp_path / "pill.js"
    script.write_text(js_function("liveSmoothArea") + js_function("liveAreaText")
                      + "\nvar prev = null, out = [];\n"
                      "JSON.parse(process.argv[2]).forEach(function (raw) {\n"
                      "  prev = liveSmoothArea(prev, raw); out.push([prev, liveAreaText(prev)]);\n"
                      "});\nconsole.log(JSON.stringify(out));\n", encoding="utf-8")
    res = subprocess.run([node, str(script), json.dumps(calls)], capture_output=True, text=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_pill_css_is_steady_and_readable():
    rule = css_rule(".livepill")
    assert "tabular-nums" in rule
    assert re.search(r"min-width:\d+", rule)
    m = re.search(r"font:[^;]*?(\d+)px", rule)
    assert m and int(m.group(1)) >= 13
    assert "pointer-events:none" in rule


def test_pill_sits_top_left_clear_of_zoom_buttons():
    rule = css_rule(".livepill")
    assert "left:8px" in rule
    assert "translateX(-50%)" not in rule
    assert "max-width:calc(100% - 64px)" in rule


def test_pill_keeps_accessible_text():
    assert "Cleaning: " in HTML and "square metres" in HTML
    assert "aria-label" in HTML[HTML.index("livepill"):]


def test_area_never_shown_lower_within_a_run(tmp_path):
    out = run_js([3.4, 2.9, 3.6, 3.2, 4.1], tmp_path)
    shown = [o[0] for o in out]
    assert shown == sorted(shown)
    assert shown == [3.4, 3.4, 3.6, 3.6, 4.1]
    assert out[0][1] == "3.4"


def test_big_drop_means_a_new_run(tmp_path):
    out = run_js([12.0, 12.4, 1.0, 1.3], tmp_path)
    assert [o[0] for o in out] == [12.0, 12.4, 1.0, 1.3]


def test_text_is_whole_numbers_from_ten(tmp_path):
    out = run_js([9.94, 10.4, 25.6], tmp_path)
    assert [o[1] for o in out] == ["9.9", "10", "26"]


def test_shown_minutes_tick_on_between_reads(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    script = tmp_path / "min.js"
    script.write_text(js_function("liveShownMin") + "\nconsole.log(JSON.stringify(JSON.parse(process.argv[2]).map(function (c) { return liveShownMin(c[0], c[1]); })));\n", encoding="utf-8")
    res = subprocess.run([node, str(script), json.dumps([[12, 0], [12, 59000], [12, 60000], [12, 600000], [None, 5000]])], capture_output=True, text=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == [12, 12, 13, 13, None]  # whole minutes from HA, +1 once a minute passed with no new value; never more than +1


def test_long_durations_read_as_days_and_hours(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    script = tmp_path / "dur.js"
    script.write_text(js_function("durText") + "\nconsole.log(JSON.stringify(JSON.parse(process.argv[2]).map(durText)));\n", encoding="utf-8")
    res = subprocess.run([node, str(script), json.dumps([0, 27, 59.6, 60, 121, 1046, 1440, 1740, 2880.4])], capture_output=True, text=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == ["0 min", "27 min", "1h", "1h", "2h 1m", "17h 26m", "1d", "1d 5h", "2d"]
