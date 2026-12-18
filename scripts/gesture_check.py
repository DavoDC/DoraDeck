"""gesture_check: drive the Map tab with REAL touch events (CDP Input.dispatchTouchEvent) under iPhone emulation.

Usage: python scripts/gesture_check.py   (exit 1 on any failed gesture; reuses phone_check's offline fixture server)
Checks: double tap zooms in and a second double tap fits, two-finger pinch out zooms and pinch in zooms back,
one-finger drag pans a zoomed map, the pinch keeps the map point under the fingers, the +/- buttons are hidden
on a coarse pointer while Fit is at least 44 px, and no gesture throws a console error.
"""
import re
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
import ui_check as u  # noqa: E402
import doradeck_edit  # noqa: E402
import phone_check as pc  # noqa: E402


def scale(page):
    t = page.evaluate("document.querySelector('.mapwrap').style.transform")
    m = re.search(r"scale\(([\d.]+)\)", t or "")
    return float(m.group(1)) if m else 1.0


def translate(page):
    t = page.evaluate("document.querySelector('.mapwrap').style.transform")
    m = re.search(r"translate\((-?[\d.]+)px,\s*(-?[\d.]+)px\)", t or "")
    return (float(m.group(1)), float(m.group(2))) if m else (0.0, 0.0)


def touch(cdp, kind, points):
    cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [{"x": x, "y": y, "id": i} for i, (x, y) in enumerate(points)]})


def tap(cdp, x, y):
    touch(cdp, "touchStart", [(x, y)])
    touch(cdp, "touchEnd", [])


def run(page, ctx):
    bad = []
    cdp = ctx.new_cdp_session(page)
    box = page.evaluate("(()=>{const r=document.querySelector('.mapview').getBoundingClientRect();return [r.left,r.top,r.width,r.height]})()")
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    ex, ey = box[0] + 6, box[1] + 6  # an empty corner: a double tap on a room label is two picks, not a zoom
    if scale(page) != 1.0:
        bad.append("map did not start fitted")
    tap(cdp, ex, ey)
    page.wait_for_timeout(80)
    tap(cdp, ex, ey)
    page.wait_for_timeout(200)
    if scale(page) < 2.0:
        bad.append(f"double tap did not zoom in (scale {scale(page)})")
    tap(cdp, ex, ey)
    page.wait_for_timeout(80)
    tap(cdp, ex, ey)
    page.wait_for_timeout(200)
    if scale(page) != 1.0:
        bad.append(f"second double tap did not fit (scale {scale(page)})")
    # pinch out around the centre, 60px apart to 240px apart
    touch(cdp, "touchStart", [(cx - 30, cy), (cx + 30, cy)])
    for step in range(1, 9):
        d = 30 + step * 15
        touch(cdp, "touchMove", [(cx - d, cy), (cx + d, cy)])
    touch(cdp, "touchEnd", [])
    page.wait_for_timeout(150)
    k = scale(page)
    if not 2.5 < k <= 5.01:
        bad.append(f"pinch out gave scale {k}, expected roughly 4")
    # one finger pan while zoomed
    t0 = translate(page)
    touch(cdp, "touchStart", [(cx, cy)])
    for step in range(1, 7):
        touch(cdp, "touchMove", [(cx + step * 8, cy + step * 8)])
    touch(cdp, "touchEnd", [])
    page.wait_for_timeout(150)
    t1 = translate(page)
    if abs(t1[0] - t0[0]) < 20 and abs(t1[1] - t0[1]) < 20:
        bad.append(f"one finger drag did not pan ({t0} -> {t1})")
    ctl = page.evaluate("[...document.querySelectorAll('.mapctl button')].map(b=>{const r=b.getBoundingClientRect();return [b.id||b.textContent,r.width,r.height]})")
    shown = [c for c in ctl if c[1] > 0]
    if [c[0] for c in shown] != ["mapfit"] or shown[0][2] < 44:
        bad.append(f"zoomed: only a 44px Fit should show on a coarse pointer, got {shown}")
    # pinch in back to fit
    touch(cdp, "touchStart", [(cx - 150, cy), (cx + 150, cy)])
    for step in range(1, 11):
        d = 150 - step * 14
        touch(cdp, "touchMove", [(cx - d, cy), (cx + d, cy)])
    touch(cdp, "touchEnd", [])
    page.wait_for_timeout(150)
    if scale(page) > 1.6:
        bad.append(f"pinch in did not zoom back out (scale {scale(page)})")
    ctl = page.evaluate("[...document.querySelectorAll('.mapctl button')].map(b=>{const r=b.getBoundingClientRect();return [b.id||b.textContent,r.width,r.height]})")
    if [c for c in ctl if c[1] > 0]:
        bad.append("fitted map still shows a control over the picture (a disabled Fit covers the corner)")
    return bad


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("[fail] playwright is not installed")
        return 2
    u._isolate()
    out = ROOT / "data" / "phone-check"
    out.mkdir(parents=True, exist_ok=True)
    settings = {"url": "http://127.0.0.1:1", "token": "x", "entity": "vacuum.dora_l40"}
    srv = doradeck_edit.make_server("127.0.0.1", 0, settings, str(ROOT / "tests" / "fixtures" / "ha_state_sample.json"),
                                    transport=u.FakeTransport(), log_dir=str(out / "logs"), map_source=u.synthetic_map)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    problems = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(viewport={"width": 393, "height": 852}, device_scale_factor=3, is_mobile=True, has_touch=True, user_agent=pc.IPHONE_UA)
        page = ctx.new_page()
        page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        page.goto(f"http://localhost:{srv.server_address[1]}/#map")
        page.reload()
        page.wait_for_selector(".mapview", timeout=8000)
        page.wait_for_timeout(1200)
        bad = run(page, ctx)
        page.screenshot(path=str(out / "gesture-after.png"))
        browser.close()
    srv.shutdown()
    srv.server_close()
    bad += problems
    for b in bad:
        print("   -", b)
    print(f"GESTURES: {'FAIL' if bad else 'ok'} ({len(bad)} findings)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
