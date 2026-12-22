"""ui_check prints characters a cp1252 console cannot show, and takes the schedule grid shot with the review dialog closed."""
import io
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
import ui_check as u  # noqa: E402


def _fake_playwright(monkeypatch, page):
    """Stands in for playwright: every browser call goes to the given fake page. No browser starts."""
    browser = mock.MagicMock()
    browser.new_page.return_value = page
    pw = mock.MagicMock()
    pw.chromium.launch.return_value = browser
    ctx = mock.MagicMock()
    ctx.__enter__.return_value = pw
    ctx.__exit__.return_value = False
    api = mock.MagicMock()
    api.sync_playwright.return_value = ctx
    monkeypatch.setitem(sys.modules, "playwright", mock.MagicMock())
    monkeypatch.setitem(sys.modules, "playwright.sync_api", api)


def _fake_server(monkeypatch):
    """Stands in for the DoraDeck server: nothing listens, no robot or Home Assistant is reached."""
    srv = mock.MagicMock()
    srv.RequestHandlerClass = type("Handler", (), {})
    srv.server_address = ("127.0.0.1", 9)
    monkeypatch.setattr(u.doradeck_edit, "make_server", lambda *a, **k: srv)


def test_text_with_non_cp1252_characters_prints_on_a_cp1252_console(monkeypatch, tmp_path):
    page = mock.MagicMock()
    page.inner_text.return_value = "Run \u21ba now"  # an arrow cp1252 cannot encode
    page.evaluate.return_value = 800
    _fake_playwright(monkeypatch, page)
    _fake_server(monkeypatch)
    console = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")  # strict, as a cp1252 console is
    monkeypatch.setattr(sys, "stdout", console)
    u.main(["ui_check.py", "web", "--out", str(tmp_path)])
    console.flush()
    text = console.buffer.getvalue().decode("cp1252")
    assert "Run ? now" in text


def _edit_page():
    page = mock.MagicMock()
    page.locator.return_value.count.return_value = 0  # no dropdowns or menus: the flow's checks just fail, which is fine here
    page.inner_text.return_value = ""
    page.evaluate.side_effect = lambda script, *a, **k: (
        800 if "documentElement.scrollWidth" in script
        else {"rows": 6, "bad": 1, "sum": "", "sh": 1, "ih": 1, "n": 0, "bad_panels": 0})
    return page


def _review_state_at_desktop_shot(page):
    """Walk the page's calls in order: returns (review dialog was ever open, dialog open when the desktop shot was taken,
    the tab last picked by name before the desktop shot)."""
    open_now, seen_open, at_shot, tab = False, False, None, None
    for c in page.mock_calls:
        if c[0] == "wait_for_selector" and c.args and "Review changes" in c.args[0]:
            open_now = c.kwargs.get("state") != "detached"
            seen_open = seen_open or open_now
        if c[0] == "get_by_role" and c.args[:1] == ("tab",) and at_shot is None:
            tab = c.kwargs.get("name")
        if c[0] == "evaluate" and c.args and "location.hash = 'history'" in c.args[0] and at_shot is None:
            tab = "History"  # the History flow switches tabs by hash, not by clicking the tab
        if c[0] == "screenshot" and str(c.kwargs.get("path", "")).endswith("edit-desktop.png"):
            at_shot = open_now
    return seen_open, at_shot, tab


def test_grid_desktop_shot_is_taken_with_the_review_dialog_closed(monkeypatch, tmp_path):
    page = _edit_page()
    _fake_playwright(monkeypatch, page)
    _fake_server(monkeypatch)
    monkeypatch.setattr(u, "_isolate", lambda: None)
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    u.main(["ui_check.py", "edit", "--out", str(tmp_path)])
    seen_open, at_shot, tab = _review_state_at_desktop_shot(page)
    assert seen_open, "the review dialog was never opened, so the test proves nothing"
    assert at_shot is not None, "no desktop shot of the edit page was taken"
    assert at_shot is False, "the desktop grid shot was taken while the review dialog was open"
    assert tab == "Schedule", "the desktop shot was not of the schedule grid (last tab picked: %r)" % tab
