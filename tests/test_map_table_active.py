"""The Map table lists the rooms of the ACTIVE floor, whichever floor tab is being viewed on the Map page."""
import json
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))


def test_table_rooms_stay_the_active_floors_while_the_other_floor_is_viewed(tmp_path):
    pw = pytest.importorskip("playwright.sync_api")
    import ui_check as u
    srv, _robot = u.make_map_server(str(ROOT / "tests" / "fixtures" / "ha_state_sample.json"), tmp_path)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/"  # not localhost: Windows tries ::1 first and waits ~2 s
    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome", headless=True)
        except Exception:
            pytest.skip("Chrome is not available")
        page = browser.new_page()
        page.goto(url)
        page.get_by_role("tab", name="Map", exact=True).click()
        page.wait_for_selector(".mapwrap.ready", timeout=8000)
        rows = "#tablebox tbody tr td:first-child"
        page.wait_for_selector(rows, state="attached", timeout=8000)
        active = page.locator(rows).all_inner_texts()
        assert active
        page.get_by_role("button", name="FirstMap").click()
        page.wait_for_selector("text=Viewing FirstMap, read only.", timeout=8000)
        page.wait_for_timeout(800)
        assert page.locator(rows).all_inner_texts() == active
        browser.close()
    srv.shutdown()
