"""A pane's visible h2 must not repeat its nav tab label (the tab already names the view).

The tab labels come from the TABS array in src/editor_ui.html; each pane is a <section id="pane-*"> whose
accessible name is its aria-label. Duplicate visible titles waste vertical space, so the h2 goes and the
aria-label keeps the name for assistive tech.
"""
import re
from pathlib import Path

HTML = (Path(__file__).resolve().parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")


def tab_labels():
    m = re.search(r"var TABS = \[(.*?)\];", HTML, re.S)
    assert m, "TABS array missing"
    return dict(re.findall(r"\['(\w+)',\s*'([^']+)'\]", m.group(1)))


def panes():
    # each pane section, with its id, aria-label and the text of its first h2 (None when it has no h2)
    out = []
    for m in re.finditer(r'<section id="pane-(\w+)"([^>]*)>(.*?)</section>', HTML, re.S):
        attrs, body = m.group(2), m.group(3)
        label = re.search(r'aria-label="([^"]*)"', attrs)
        h2 = re.search(r"<h2>([^<]*)</h2>", body)
        out.append((m.group(1), label.group(1) if label else None, h2.group(1) if h2 else None))
    return out


def test_tabs_and_panes_are_found():
    assert len(tab_labels()) == 6
    assert len(panes()) == 5


def test_no_pane_h2_repeats_a_nav_tab_label():
    labels = set(tab_labels().values())
    clashes = [(pid, h2) for pid, _label, h2 in panes() if h2 is not None and h2 in labels]
    assert not clashes, "pane h2 repeats its tab label: %r" % clashes


def test_each_pane_keeps_its_accessible_name():
    names = {pid: label for pid, label, _h2 in panes()}
    assert names == {"map": "Map", "table": "Map Table", "history": "Cleaning history", "overview": "Overview", "settings": "Settings"}


def test_map_tab_has_a_select_several_rooms_box_defaulting_to_one_room():
    html = (Path(__file__).resolve().parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "Select several rooms" in html
    assert "S.multi = false" in html and "S.mapSel = i >= 0 ? [] : [r.id]" in html
