"""Reloading on the Map tab must paint the stored map at once, not wait for the state read or the PNG."""
from pathlib import Path

UI = (Path(__file__).resolve().parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")


def test_map_picture_is_stored_between_reloads():
    assert "doradeck.imgs" in UI and "localStorage.setItem('doradeck.imgs'" in UI


def test_map_read_starts_before_the_state_read_finishes():
    i = UI.index("if (mapTab()) loadMap();")
    assert i < UI.index("refresh().then(function () {", i)
