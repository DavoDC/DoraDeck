"""Only the label chip selects a room on the Map page: the room box is click-through, the chip takes the click.

The behaviour itself is asserted in a real browser by scripts/ui_check.py map (label_select_checks); this pins the CSS
rules it depends on so a stylesheet edit cannot make the room area clickable again.
"""
import re
from pathlib import Path

HTML = (Path(__file__).resolve().parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")


def rule(selector):
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", HTML)
    assert m, selector + " rule missing"
    return m.group(1).replace(" ", "")


def test_room_box_is_click_through():
    assert "pointer-events:none" in rule(".mapwrap .room")


def test_label_chip_takes_the_click_and_is_not_click_through():
    on = rule(".mapwrap.own .room:not(:disabled) .tag")
    assert "pointer-events:auto" in on
    base = rule(".mapwrap.own .room .tag")
    assert "pointer-events:none" not in base


def test_room_selection_handler_is_still_on_the_room_button():
    assert "S.mapSel.push(r.id)" in HTML and "b.appendChild(h('span', {class: 'tag'" in HTML
