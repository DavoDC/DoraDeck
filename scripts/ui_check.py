"""ui_check: load a DoraDeck page in a real browser against the offline fixture (WS-072).

Usage: python scripts/ui_check.py [edit|web|map] [--fixture FILE] [--out DIR]
"map" serves a synthetic two floor map (no robot, no Home Assistant, a fake transport) and checks the Map tab,
the floor switcher and the confirm dialog.
Starts the chosen server in-process on a free loopback port (fixture, so no robot is touched),
screenshots desktop and phone widths into data/ui-check/ (gitignored), and exits 1 on any console
error or warning, page error, failed request or CSP violation. Needs playwright and Chrome.
"""
import argparse
import io
import json
import re
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import doradeck_edit  # noqa: E402

WIDTHS = {"desktop": 1280, "phone": 390}


def edit_flow(page, out):
    """Add a Monday task, edit an existing one, open the review. Returns a list of failures."""
    fails = []

    def expect(cond, what):
        if not cond:
            fails.append("flow: " + what)

    page.set_viewport_size({"width": WIDTHS["desktop"], "height": 900})
    page.get_by_role("button", name="+ Add Mon").first.click()
    page.fill("#f-time", "13:00")
    page.get_by_role("button", name="Zone A", exact=True).click()  # a room the fixture's own state lists (the drawer shows those)
    page.screenshot(path=str(out / "edit-drawer.png"))
    page.get_by_role("button", name="Save to draft").click()
    expect("No changes" not in page.inner_text("#bar"), "draft bar still says no changes after saving a task")
    page.locator("#week button", has_text="task 12").first.click()
    expect("Edit task 12" in page.inner_text("#overlay"), "existing task did not open for editing")
    page.get_by_role("button", name="Cancel").click()
    # one room dropdown on the Map table: a change asks first, the dialog names it, Cancel sends nothing
    page.get_by_role("tab", name="Map Table", exact=True).click()
    room = page.get_by_label("suction for Room A", exact=True)
    room.wait_for(timeout=8000)
    wk = page.locator("select[aria-label^='weekly for']")  # every Per week dropdown, Daily rows included
    expect(wk.count() > 0, "no Per week dropdowns on the Map table")
    expect(not any(wk.nth(i).is_disabled() for i in range(wk.count())), "a Per week dropdown is disabled")
    colop = page.get_by_label("Set every room: Order", exact=True)  # the column menu replaced the old Set all rooms dropdown
    colop.click()
    items = page.locator(".colpop [role=menuitem]").all_inner_texts()
    expect("Order by Per week" in items and "Clear the order" in items, "Order column menu items are wrong: %r" % items)
    page.locator("#roomtab").screenshot(path=str(out / "edit-map-table.png"))
    page.keyboard.press("Escape")
    expect(page.locator(".colpop").count() == 0, "Escape did not close the column menu")
    before = room.input_value()
    room.select_option(next(v for v in ("0", "1", "2", "3") if v != before))
    page.wait_for_selector("[role=alertdialog]", timeout=8000)
    dialog = page.locator("[role=alertdialog]").inner_text()
    expect("Change Room A suction?" in dialog, "confirm dialog title does not name the room dropdown change")
    expect("Set Room A suction to" in dialog, "confirm dialog text does not say what the change will do")
    page.screenshot(path=str(out / "edit-confirm.png"))
    page.locator("[role=alertdialog]").get_by_role("button", name="Cancel").click()
    expect(page.locator("[role=alertdialog]").count() == 0, "confirm dialog did not close on Cancel")
    expect(room.input_value() == before, "room dropdown kept the new value after Cancel")
    page.get_by_role("tab", name="Schedule").click()
    page.get_by_role("button", name="Review changes").click()
    page.wait_for_selector("[role=dialog] h3:has-text('Review changes')", timeout=5000)
    page.screenshot(path=str(out / "edit-review.png"))
    send = page.get_by_role("button", name="Send to robot")
    expect(send.is_disabled(), "Send to robot is enabled but writes are off or the source is a fixture")
    page.get_by_role("button", name="Back to editing").click()  # close the review so the grid shot below shows the grid
    page.wait_for_selector("[role=dialog] h3:has-text('Review changes')", state="detached", timeout=5000)
    return fails


ROOM_BOXES = {  # id: (name, pixel box x0, y0, x1, y1, colour index); one room per robot colour
    1: ("Room A", (30, 30, 150, 120), 1), 2: ("Room B", (150, 30, 270, 120), 3),
    3: ("Room C", (30, 120, 150, 210), 0), 4: ("Room D", (150, 120, 270, 210), 2)}
ROOM_RGB = {0: (171, 199, 248), 1: (249, 224, 125), 2: (184, 227, 255), 3: (184, 217, 141)}  # the robot's four room colours


BAKED_ROBOT, BAKED_DOCK = (117, 117, 117, 255), (43, 218, 130, 255)


def synthetic_map():
    """A made-up map: (camera attributes, PNG bytes). Calibration: 1000 vacuum units = 80 px, x runs down, y runs right."""
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (300, 240), (213, 220, 224, 255))
    d = ImageDraw.Draw(im)
    rooms = {}
    for rid, (name, (x0, y0, x1, y1), ci) in ROOM_BOXES.items():
        d.rectangle((x0, y0, x1 - 1, y1 - 1), fill=ROOM_RGB[ci] + (255,))
        rooms[str(rid)] = {"room_id": rid, "name": name, "color_index": ci,
                           "x0": (y0 - 20) / 0.08, "y0": (x0 - 20) / 0.08, "x1": (y1 - 20) / 0.08, "y1": (x1 - 20) / 0.08}
        rooms[str(rid)].update(x=(rooms[str(rid)]["x0"] + rooms[str(rid)]["x1"]) / 2,  # the seed inside the room: planner.measure_areas needs it
                               y=(rooms[str(rid)]["y0"] + rooms[str(rid)]["y1"]) / 2)
    for (cx, cy, r, col) in ((140, 140, 29, BAKED_ROBOT), (44, 180, 28, BAKED_DOCK)):  # the icons the integration paints into its image
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=col)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    cam = {"vacuum_position": {"x": 1500, "y": 1500, "a": 0}, "charger_position": {"x": 2000, "y": 300, "a": 0},
           "calibration_points": [{"vacuum": {"x": 0, "y": 0}, "map": {"x": 20, "y": 20}},
                                  {"vacuum": {"x": 1000, "y": 0}, "map": {"x": 20, "y": 100}},
                                  {"vacuum": {"x": 0, "y": 1000}, "map": {"x": 100, "y": 20}}], "rooms": rooms}
    return cam, buf.getvalue()


class FakeTransport:
    """Nothing is ever sent: writes are off."""
    ENABLED = False

    def send(self, value):
        raise AssertionError("ui_check never sends")

    def delete(self, task_id):
        raise AssertionError("ui_check never deletes")

    def read(self):
        return ""


def _isolate():
    """Like the tests: the example planner file, never the owner's, and port 1 ('nothing listens') refuses at once."""
    import socket
    import planner
    planner.PLANNER_FILE = planner.EXAMPLE_FILE
    real = socket.create_connection

    def create(address, *a, **k):
        if address[1] == 1:
            raise ConnectionRefusedError(10061, "refused (ui_check shortcut)")
        return real(address, *a, **k)
    socket.create_connection = create


def daily_planner_file(out, room):
    """A copy of the example planner with one room saved as Daily (cleans_per_week 7). Written under the ui-check folder,
    never the owner's config/planner.json or the tracked example."""
    import planner
    cfg = json.loads(Path(planner.EXAMPLE_FILE).read_text("utf-8"))
    cfg.setdefault("cleans_per_week", {})[room] = 7
    path = Path(out) / "planner-ui-check.json"
    path.write_text(json.dumps(cfg, indent=2) + "\n", "utf-8")
    return path


def fake_live_read(robot, pos):
    """A stand-in for the real live read that follows robot['state']: offline ('unavailable' or 'unknown') it raises
    OSError, which is what the real read does offline (the server answers 503 ok:false); online it is a cleaning robot at pos."""
    def read(_settings):
        if robot["state"] in ("unavailable", "unknown"):
            raise OSError("robot offline (fake read)")
        return {"ok": True, "state": "cleaning", "cleaning_time": 12.4, "cleaned_area": 8.7,
                "robot_position": {"x": pos[0], "y": pos[1]}, "charger_position": None, "generated_at": "ui-check"}
    return read


def offline_saved(state):
    """A saved floor read while the robot is offline: the picture, but no room boxes and no calibration (as the integration serves it)."""
    cam, png = synthetic_map()
    return {k: v for k, v in cam.items() if k not in ("rooms", "calibration_points", "vacuum_position", "charger_position")}, png


def make_map_server(fixture, out):
    """Returns (server, robot). robot is the state dict the server reads on every request: set robot['state'] to
    'unavailable' to take the robot offline on the running server (no src/ change: the loader is the only switch)."""
    _isolate()
    import planner
    planner.PLANNER_FILE = daily_planner_file(out, "Room B")  # Room B is Daily; set_weekly writes only this copy
    settings = {"url": "http://127.0.0.1:1", "token": "x", "entity": "vacuum.dora_l40"}
    state = json.loads(Path(fixture).read_text("utf-8"))
    state["state"] = "docked"  # the floor switch is only offered while docked
    floors = [{"key": "current", "name": "groundmap", "active": True},
              {"key": "saved1", "name": "firstmap", "active": False, "map_id": 2}]
    # the online robot: a live read in robot units, inside the synthetic map (the server's /api/live reads this name at call time)
    doradeck_edit.live_read = fake_live_read(state, (500, 500))
    srv = doradeck_edit.make_server("127.0.0.1", 0, settings, None, transport=FakeTransport(), loader=lambda: state,
                                    log_dir=str(out / "logs"), snapshot_dir=str(out / "snapshots"), map_source=synthetic_map,
                                    maps_source=lambda: floors, saved_source=lambda k: offline_saved(state) if state['state'] == 'unavailable' else synthetic_map(),
                                    cache_dir=out / 'cache')
    return srv, state


def icon_checks(page, expect, tag):
    """The page's own white robot and green dock replace the icons baked into the PNG: both SVGs exist once, neither is
    a big marker, and the served PNG has no grey robot disc or green dock disc left at their positions."""
    from PIL import Image
    for _ in range(40):  # the saved-position robot is drawn with the map, the live one a moment later
        if page.locator(".mapwrap .robotdot svg").count() == 1:
            break
        page.wait_for_timeout(100)
    expect(page.locator(".mapwrap .robotdot").count() == 1, tag + ": robot marker count is not 1")
    expect(page.locator(".mapwrap .robotdot svg").count() == 1, tag + ": robot SVG missing")
    expect(page.locator(".mapwrap .robotdot svg .lidar").count() == 1, tag + ": robot SVG has no lidar bump")
    expect(page.locator(".mapwrap .dockicon").count() == 1, tag + ": dock marker count is not 1")
    expect(page.locator(".mapwrap .dockicon svg circle.dockdisc").count() == 1, tag + ": dock SVG has no green disc")
    expect(page.locator(".mapwrap .dockicon svg path.bolt").count() == 1, tag + ": dock SVG has no lightning bolt")
    for sel in (".mapwrap .robotdot", ".mapwrap .dockicon"):
        box = page.locator(sel).first.bounding_box() if page.locator(sel).count() else None
        expect(bool(box) and 8 <= box["width"] <= 60, tag + ": " + sel + " is not a small marker (" + str(box and box["width"]) + " px)")
    base = page.url.split("#")[0]
    m = page.request.get(base + "api/map").json()
    img = Image.open(io.BytesIO(page.request.get(base + "api/map.png").body())).convert("RGBA")
    for key, col in (("robot", BAKED_ROBOT), ("charger", BAKED_DOCK)):
        pt = m.get(key)
        expect(bool(pt), tag + ": /api/map has no " + key + " position")
        if pt:
            expect(img.getpixel((pt["x"], pt["y"])) != col, tag + ": the baked " + key + " disc is still in the served map")


def label_select_checks(page, expect, out):
    """Only the label chip selects a room: a click on a label toggles that room, a click on bare room area does nothing."""
    pressed = "() => [...document.querySelectorAll('.mapwrap .room')].map(b => b.getAttribute('aria-pressed') === 'true')"
    free = """() => [...document.querySelectorAll('.mapwrap .room')].map(b => {
        const r = b.getBoundingClientRect(), tags = [...document.querySelectorAll('.mapwrap .tag')].map(t => t.getBoundingClientRect());
        const m = document.querySelector('.mapwrap').getBoundingClientRect();
        for (const fx of [.1, .9, .5]) for (const fy of [.1, .9, .5]) {
            const x = r.left + r.width * fx, y = r.top + r.height * fy;
            if (x < m.left + 2 || x > m.right - 2 || y < m.top + 2 || y > m.bottom - 2) continue;
            if (!tags.some(t => x >= t.left - 4 && x <= t.right + 4 && y >= t.top - 4 && y <= t.bottom + 4)) return [x, y];
        }
        return null; })"""
    n = page.locator(".mapwrap .room").count()
    expect(n >= 4 and not any(page.evaluate(pressed)), "label select: map did not start with rooms unselected")
    spots = page.evaluate(free)
    tested = 0
    for i, spot in enumerate(spots):  # bare area first: nothing may change
        if spot:
            page.mouse.click(spot[0], spot[1])
            tested += 1
    expect(tested >= 1, "label select: no bare room area to click")
    expect(not any(page.evaluate(pressed)), "label select: a click on room area selected a room")
    for i in range(n):  # each label alone selects exactly its room, and a second click clears it
        tag = page.locator(".mapwrap .room .tag").nth(i)
        tag.click()
        want = [j == i for j in range(n)]
        expect(page.evaluate(pressed) == want, f"label select: clicking label {i} did not select exactly that room")
        if i == min(1, n - 1):
            page.screenshot(path=str(out / "map-label-selected.png"))
        tag.click()
        expect(not any(page.evaluate(pressed)), f"label select: second click on label {i} did not clear it")


def map_flow(page, out, robot):
    """Open Map, read the floor names, view the other floor, open the switch dialog and cancel it. Returns failures."""
    fails = []

    def expect(cond, what):
        if not cond:
            fails.append("flow: " + what)

    page.set_viewport_size({"width": WIDTHS["desktop"], "height": 900})
    page.get_by_role("tab", name="Map", exact=True).click()
    page.wait_for_selector(".mapwrap.ready", timeout=8000)
    try:  # the first /api/live read draws the marker a moment after the map
        page.wait_for_selector(".mapwrap .robotdot", state="attached", timeout=8000)
    except Exception:
        pass  # the expect below reports the miss
    dot = page.locator(".mapwrap .robotdot")
    expect(dot.count() == 1, "robot marker missing on the live map")
    if dot.count() == 1:
        box = dot.bounding_box()
        expect(bool(box) and box["width"] <= 60, "robot marker is wider than 60 px")
    expect(page.locator(".mapwrap .livepill").count() == 1, "progress pill missing while cleaning")
    expect(page.locator(".mapwrap .tag").count() >= 4, "room labels missing on the live map")
    expect(page.get_by_role("button", name="FirstMap").count() == 1, "floor tab is not shown as FirstMap")
    icon_checks(page, expect, "online")
    label_select_checks(page, expect, out)
    try:  # the fixture robot sits under the pill: the pill must step aside (a poll redraw re-checks every 2 s)
        page.wait_for_selector(".mapwrap .livepill.dim", state="attached", timeout=6000)
    except Exception:
        expect(False, "progress pill did not fade while the robot was under it")
    page.screenshot(path=str(out / "map-live.png"))
    # the live marker follows the fake read: two inside points extend the trail, a point far outside hides the marker
    def set_robot(x, y):
        doradeck_edit.live_read = fake_live_read(robot, (x, y))

    def dot_style():
        return page.evaluate("() => { const d = document.querySelector('.mapwrap .robotdot'); return d ? d.getAttribute('style') : null; }")

    def trail_points():
        return page.evaluate("() => { const p = document.querySelector('.mapwrap .robottrail polyline'); return p ? p.getAttribute('points').trim().split(/\\s+/).length : 0; }")

    before = dot_style()
    set_robot(1200, 1800)  # inside the map; the page's own 5 s cleaning poll reads it (livePoll is inside the page's IIFE)
    try:
        page.wait_for_function("(s) => { const d = document.querySelector('.mapwrap .robotdot'); return !!d && d.getAttribute('style') !== s; }", arg=before, timeout=7000)
    except Exception:
        pass  # the expect below reports the miss
    moved = dot_style()
    expect(moved is not None and moved != before, "robot marker did not move to the second inside live position")
    inside_trail = trail_points()
    expect(inside_trail >= 2, "live trail has fewer than 2 points after two inside reads")
    set_robot(-4000, -4000)  # far outside the drawn map
    try:
        page.wait_for_function("() => !document.querySelector('.mapwrap .robotdot')", timeout=7000)
    except Exception:
        pass  # the expect below reports the miss
    expect(dot_style() is None, "robot marker drawn outside the map image (position is off the picture)")
    expect(trail_points() == inside_trail, "an outside live point was added to the trail")
    page.get_by_role("button", name="FirstMap").click()
    page.wait_for_selector("text=Viewing FirstMap, read only.", timeout=8000)
    page.screenshot(path=str(out / "map-saved-floor.png"))
    try:  # the Map table keeps the ACTIVE floor rooms while the second floor is the one being viewed
        page.wait_for_selector("#tablebox tbody tr", state="attached", timeout=5000)
    except Exception:
        pass  # the expect below reports the miss
    expect(page.locator("#tablebox tbody tr").count() > 0, "Map table has no active floor rooms while the second floor is viewed")
    page.get_by_role("tab", name="Map Table", exact=True).click()
    for _ in range(3):  # the page re-draws the table on its own refresh; a shot taken mid-redraw just retries
        try:
            page.locator("#roomtab").screenshot(path=str(out / "map-table-while-viewing-other.png"), timeout=5000)
            break
        except Exception:
            page.wait_for_timeout(500)
    page.get_by_role("tab", name="Map", exact=True).click()
    page.get_by_role("button", name="Make active", exact=True).click()
    page.wait_for_selector("[role=alertdialog]", timeout=5000)
    page.screenshot(path=str(out / "map-confirm.png"))
    body = page.inner_text("body")
    expect("groundmap" not in body and "firstmap" not in body, "a floor name is shown in lower case")
    page.get_by_role("button", name="Cancel").click()
    expect(page.locator("[role=alertdialog]").count() == 0, "confirm dialog did not close on Cancel")
    return fails


def offline_map_flow(page, out):
    """Robot offline (the server reads 'unavailable'): every Per week dropdown stays enabled, the Daily room too, a change
    sticks, and the Set all control is not clipped. Returns failures."""
    fails = []

    def expect(cond, what):
        if not cond:
            fails.append("flow: " + what)

    try:  # the Map view's first /api/live read must come back 503 (robot offline); allow 7 s for that first poll
        with page.expect_response(lambda r: "/api/live" in r.url and r.status == 503, timeout=7000):
            page.get_by_role("tab", name="Map", exact=True).click()
    except Exception:
        expect(False, "offline: no 503 from /api/live on the Map view within 7 s")
    page.wait_for_selector(".mapwrap.ready", timeout=8000)
    icon_checks(page, expect, "offline")  # offline the robot and dock still show, at the saved positions
    page.screenshot(path=str(out / "map-offline.png"))
    expect(page.locator(".mapwrap .livepill").count() == 0, "offline: progress pill is shown while the robot is offline")
    page.get_by_role("tab", name="Map Table", exact=True).click()
    room = page.get_by_label("suction for Room A", exact=True)
    try:
        room.wait_for(timeout=8000)
    except Exception:
        return fails + ["flow: offline: no suction row for Room A; table reads: " + page.inner_text("#tablebox")[:300].replace("\n", " | ")]
    expect(room.is_disabled(), "offline: suction for Room A is enabled, so the page did not read the robot as offline")
    wk = page.locator("select[aria-label^='weekly for']")  # every Per week dropdown, Daily rows included
    expect(wk.count() >= 4, "offline: fewer than four Per week dropdowns on the Map table (%d)" % wk.count())
    off = [wk.nth(i).get_attribute("aria-label") for i in range(wk.count()) if wk.nth(i).is_disabled()]
    expect(not off, "offline: Per week dropdown(s) disabled: %s" % ", ".join(off))
    daily = page.get_by_label("weekly for Room B", exact=True)
    expect(daily.input_value() == "7", "offline: Room B is not Daily (value %s)" % daily.input_value())
    print("offline per week:", ", ".join("%s=%s" % (wk.nth(i).get_attribute("aria-label"), wk.nth(i).input_value())
                                         for i in range(wk.count())))
    expect(page.get_by_label("Set every room: Per week", exact=True).count() == 1, "offline: the Per week column menu is missing")
    page.locator("#roomtab").screenshot(path=str(out / "map-offline-table.png"))
    for name, value in (("Room B", "2"), ("Room A", "7")):  # Daily -> 2, then 1 or 2 -> Daily: a change sticks and the row stays editable
        sel = page.get_by_label("weekly for " + name, exact=True)
        sel.select_option(value)
        page.wait_for_function("t => ((document.querySelector('#tablebox p.mapnote[role=status]') || {}).textContent || '').includes(t)",
                               arg=name + " saved.", timeout=8000)
        expect(sel.input_value() == value, "offline: %s Per week did not change to %s (now %s)" % (name, value, sel.input_value()))
        expect(sel.is_enabled(), "offline: %s Per week is disabled after the change" % name)
    page.locator("#roomtab").screenshot(path=str(out / "map-offline-after.png"))
    return fails


def offline_schedule_names(page, out):
    """Robot offline: no room chip on the Schedule reads 'Room N' while the names are known (the fixture's rooms are all named)."""
    fails = []
    page.get_by_role("tab", name="Schedule", exact=True).click()
    page.wait_for_selector(".rooms .chip", timeout=8000)
    chips = page.locator(".rooms .chip").all_inner_texts()
    bad = [c for c in chips if re.match(r"^Room \d+$", c.strip())]
    if not chips:
        fails.append("flow: offline schedule: no room chips")
    if bad:
        fails.append("flow: offline schedule: default room names shown: " + ", ".join(bad[:6]))
    page.screenshot(path=str(out / "schedule-offline.png"))
    print("offline schedule chips:", ", ".join(chips[:8]))
    return fails


def offline_floor_switch(page, out):
    """Offline: first floor -> second floor -> first floor. Every floor draws its room labels and room colours from its saved layout."""
    fails = []

    def check(tag, shot):
        try:
            page.wait_for_function("() => document.querySelectorAll('.mapwrap .room .tag').length >= 4", timeout=8000)
        except Exception:
            fails.append("floor switch: %s draws no room labels (flat blob)" % tag)
        page.wait_for_timeout(400)
        page.screenshot(path=str(out / shot))
        n = page.locator(".mapwrap .room").count()
        fails.extend(["floor switch: %s has only %d room boxes" % (tag, n)] if n < 4 else [])
        colours = page.evaluate("() => new Set([...document.querySelectorAll('.mapwrap .room .tag')].map(e => e.getAttribute('data-c')).filter(Boolean)).size")
        if colours < 2:
            fails.append("floor switch: %s rooms share one colour (%d)" % (tag, colours))

    page.get_by_role("tab", name="Map", exact=True).click()
    page.wait_for_selector(".mapwrap.ready", timeout=8000)
    check("first floor", "map-floor-1-down.png")
    page.get_by_role("button", name="FirstMap").click()
    page.wait_for_selector("text=Viewing FirstMap, read only.", timeout=8000)
    check("second floor", "map-floor-2-up.png")
    page.get_by_role("button", name="GroundMap").click()
    check("first floor again", "map-floor-3-down.png")
    return fails


def history_flow(page, out):
    """Open the History tab: the totals and one row per saved run must draw (history fixture below), failed runs flagged. Returns failures."""
    page.evaluate("() => { location.hash = 'history'; }")  # by hash: earlier flows can leave a panel over the tab bar
    try:
        page.wait_for_selector("#history-body tbody tr", timeout=8000)
    except Exception:
        return ["history: no run rows drew in the History tab"]
    m = page.evaluate("""() => ({rows: document.querySelectorAll('#history-body tbody tr:not(.dayrow)').length,
        bad: document.querySelectorAll('#history-body tr.bad').length, sum: document.querySelector('#history-body .hsum').innerText})""")
    print(f"history: rows={m['rows']} failed={m['bad']} totals={m['sum']!r}")
    page.screenshot(path=str(out / "history.png"))
    return [] if m["rows"] == 6 and m["bad"] == 1 else [f"history: expected 6 runs and 1 failed, got {m['rows']} and {m['bad']}"]


SETTINGS_VIEWPORTS =((1670, 645), (1280, 720))


def settings_flow(page, out):
    """Open Settings at two viewports: the page must not scroll and no panel may overflow. Returns failures."""
    fails = []
    page.get_by_role("tab", name="Settings", exact=True).click()
    page.wait_for_selector("#settings-body .sgrp", timeout=8000)
    for w, hgt in SETTINGS_VIEWPORTS:
        page.set_viewport_size({"width": w, "height": hgt})
        page.wait_for_timeout(300)
        m = page.evaluate("""() => ({sh: document.documentElement.scrollHeight, ih: window.innerHeight,
            bad: [...document.querySelectorAll('#settings-body .sgrp')].filter(e => e.scrollWidth > e.clientWidth + 1).length,
            n: document.querySelectorAll('#settings-body .sgrp').length})""")
        print(f"settings {w}x{hgt}: scrollHeight={m['sh']} viewport={m['ih']} panels={m['n']} overflowing={m['bad']}")
        if m["sh"] > m["ih"]:
            fails.append(f"settings: page scrolls at {w}x{hgt} ({m['sh']} > {m['ih']})")
        if m["bad"]:
            fails.append(f"settings: {m['bad']} panel(s) overflow at {w}x{hgt}")
        page.screenshot(path=str(out / f"settings-{w}x{hgt}.png"))
    return fails


def is_expected_console_noise(text, url):
    """True only for the offline /api/live poll's 503 (the flow asserts it). A 503 from any other URL is a problem."""
    return "status of 503" in text and ("/api/live" in url or "/api/live" in text)


def watch(page, problems, console_urls):
    """Collect console errors and warnings, page errors and failed requests into problems.
    console_urls maps a console problem's index in problems to the URL Chromium reports for that message."""
    def on_console(m):
        if m.type in ("error", "warning"):
            console_urls[len(problems)] = (m.location or {}).get("url", "")
            problems.append(f"console.{m.type}: {m.text}")

    page.on("console", on_console)
    page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
    page.on("requestfailed", lambda r: problems.append(f"requestfailed: {r.url}"))
    return page


def configure_console():
    """Print any character: a cp1252 console (no PYTHONIOENCODING) shows '?' for what it cannot encode instead of crashing."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")


def main(argv):
    configure_console()
    t0 = time.time()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("page", nargs="?", choices=("edit", "web", "map", "settings"), default="edit")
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
    if args.page == "map":
        srv, robot = make_map_server(args.fixture, out)
    elif args.page in ("edit", "settings"):  # the Map table (and its room dropdowns) needs a map: the same made-up one as the map check
        _isolate()
        srv = doradeck_edit.make_server("127.0.0.1", 0, settings, args.fixture, transport=FakeTransport(), log_dir=str(out / "logs"),
                                        map_source=synthetic_map)  # the fake transport: the review's preview never reads the robot
    else:
        srv = doradeck_edit.make_server("127.0.0.1", 0, settings, args.fixture, log_dir=str(out / "logs"))
    srv.RequestHandlerClass.history_fixture = str(ROOT / "tests" / "fixtures" / "ha_history_sample.json")  # synthetic runs for the History tab
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://localhost:{srv.server_address[1]}/"
    problems = []
    console_urls = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        page = watch(browser.new_page(viewport={"width": WIDTHS["desktop"], "height": 900}), problems, console_urls)
        page.goto(url)
        page.wait_for_timeout(1500)
        print("title:", page.title())
        print("buttons:", [b.inner_text() for b in page.query_selector_all("button")][:20])
        print("text:", page.inner_text("body")[:500].replace("\n", " | "))
        if args.page == "edit":
            problems.extend(edit_flow(page, out))
        if args.page == "map":
            problems.extend(map_flow(page, out, robot))
            robot["state"] = "unavailable"  # same server, robot now offline: the offline variant
            page = watch(browser.new_page(viewport={"width": WIDTHS["desktop"], "height": 900}), problems, console_urls)  # fresh page: the online pass left FirstMap selected
            page.goto(url)
            page.wait_for_timeout(1500)
            n = len(problems)
            problems.extend(offline_map_flow(page, out))
            problems.extend(offline_floor_switch(page, out))
            problems.extend(offline_schedule_names(page, out))
            # the offline /api/live poll is meant to 503 (the flow asserts it); drop only that console line from this page
            problems[n:] = [p for i, p in enumerate(problems[n:], n) if not is_expected_console_noise(p, console_urls.get(i, ""))]
        if args.page == "settings":
            problems.extend(settings_flow(page, out))
        if args.page == "edit":
            problems.extend(history_flow(page, out))
            page.get_by_role("tab", name="Schedule").click()  # the shots below are of the schedule grid
            page.wait_for_selector(".rooms .chip", timeout=8000)
        for name, width in WIDTHS.items():
            page.set_viewport_size({"width": width, "height": 900})
            page.wait_for_timeout(300)
            sw = page.evaluate("() => document.documentElement.scrollWidth")
            print(f"{args.page} {name}: scrollWidth={sw} viewport={width}")
            if name == "phone" and sw > width + 1:
                problems.append(f"{args.page}: page scrolls sideways at {width}px (scrollWidth {sw})")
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
