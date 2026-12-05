"""ui_check: load a DoraDeck page in a real browser against the offline fixture (WS-072).

Usage: python scripts/ui_check.py [edit|web] [--fixture FILE] [--out DIR]
Starts the chosen server in-process on a free loopback port (fixture, so no robot is touched),
screenshots desktop and phone widths into data/ui-check/ (gitignored), and exits 1 on any console
error or warning, page error, failed request or CSP violation. Needs playwright and Chrome.
"""
import argparse
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import doradeck_edit  # noqa: E402
import doradeck_web  # noqa: E402

WIDTHS = {"desktop": 1280, "phone": 390}


def edit_flow(page, out):
    """Add a Monday task, edit an existing one, open the review. Returns a list of failures."""
    fails = []

    def expect(cond, what):
        if not cond:
            fails.append("flow: " + what)

    page.set_viewport_size({"width": WIDTHS["desktop"], "height": 900})
    page.get_by_role("button", name="+ Add task").first.click()
    page.fill("#f-time", "13:00")
    page.get_by_role("button", name="Living Room").click()
    page.screenshot(path=str(out / "edit-drawer.png"))
    page.get_by_role("button", name="Save to draft").click()
    expect("No changes" not in page.inner_text("#bar"), "draft bar still says no changes after saving a task")
    page.locator("#week button", has_text="task 12").first.click()
    expect("Edit task 12" in page.inner_text("#overlay"), "existing task did not open for editing")
    page.get_by_role("button", name="Cancel").click()
    page.get_by_role("button", name="Review changes").click()
    page.wait_for_selector("[role=dialog] h3:has-text('Review changes')", timeout=5000)
    page.screenshot(path=str(out / "edit-review.png"))
    send = page.get_by_role("button", name="Send to robot")
    expect(send.is_disabled(), "Send to robot is enabled but writes are off or the source is a fixture")
    return fails


def main(argv):
    t0 = time.time()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("page", nargs="?", choices=("edit", "web"), default="edit")
    ap.add_argument("--fixture", default=str(ROOT / "tests" / "fixtures" / "ha_state_sample.json"))
    ap.add_argument("--out", default=str(ROOT / "data" / "ui-check"))
    args = ap.parse_args(argv[1:])
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("[fail] playwright is not installed (pip install playwright).")
        return 1
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    settings = {"url": "http://127.0.0.1:1", "token": "x", "entity": "vacuum.dora_l40"}
    if args.page == "edit":
        srv = doradeck_edit.make_server("127.0.0.1", 0, settings, args.fixture, log_dir=str(out / "logs"))
    else:
        srv = doradeck_web.make_server("127.0.0.1", 0, settings, args.fixture)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://localhost:{srv.server_address[1]}/"
    problems = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": WIDTHS["desktop"], "height": 900})
        page.on("console", lambda m: problems.append(f"console.{m.type}: {m.text}")
                if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        page.on("requestfailed", lambda r: problems.append(f"requestfailed: {r.url}"))
        page.goto(url)
        page.wait_for_timeout(1500)
        print("title:", page.title())
        print("buttons:", [b.inner_text() for b in page.query_selector_all("button")][:20])
        print("text:", page.inner_text("body")[:500].replace("\n", " | "))
        if args.page == "edit":
            problems.extend(edit_flow(page, out))
        for name, width in WIDTHS.items():
            page.set_viewport_size({"width": width, "height": 900})
            page.wait_for_timeout(300)
            shot = out / f"{args.page}-{name}.png"
            page.screenshot(path=str(shot), full_page=True)
            print("screenshot:", shot)
        browser.close()
    srv.shutdown()
    srv.server_close()
    print("PROBLEMS:", problems or "none", f"({time.time() - t0:.1f}s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
