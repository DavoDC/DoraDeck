"""Tray icon for the DoraDeck editor, hosted by the editor process in a daemon thread (WS-011).

Menu: Open (visible), Reload (restart on the latest code, no browser tab), an invisible default item that opens the page only on two left clicks within
0.5 s (WS-152, never default=True on Open), and Quit. Quit stops ONLY the editor, never the robot.
The icon is the one app icon (app_icon.render) with a state dot from one health verdict, read from
the editor's own /api/state over loopback, so a hung server shows as offline.
pystray and Pillow are optional, imported lazily: without them the editor runs with no icon.
DORADECK_NO_TRAY=1 opts out. A named mutex allows one tray per session.
"""
import json
import os
import threading
import time
import urllib.request
import webbrowser

import app_icon
import tray_identity

NO_TRAY_ENV = "DORADECK_NO_TRAY"
MUTEX_NAME = "Local\\DoraDeckTray"
REFRESH_SECONDS = 10
_mutex_handle = None


def requested(env=None):
    env = os.environ if env is None else env
    return env.get(NO_TRAY_ENV) != "1"


def status_text(payload):
    state = app_icon.verdict(payload)
    robot = (payload or {}).get("robot") or {}
    if state == "OFFLINE":
        return "Dora offline or not answering"
    label = str(robot.get("state", "")).replace("_", " ") or "ok"
    battery = robot.get("battery")
    return f"Dora {label}" + (f", battery {battery}%" if battery is not None else "")


def tooltip(payload):
    return "DoraDeck: " + status_text(payload)


def make_double_click_handler(open_url, window=0.5, clock=time.monotonic):
    """pystray reports a left click (as the default item), not a double click: open on two clicks within `window`."""
    last = [None]

    def click(icon=None, item=None):
        now = clock()
        if last[0] is not None and now - last[0] <= window:
            last[0] = None
            open_url()
        else:
            last[0] = now

    return click


def fetch_state(port, timeout=10.0):  # a live Home Assistant read can take several seconds
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/state", timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError):
        return None


def acquire_mutex(name=MUTEX_NAME):
    """True if this process now owns the named mutex. Held for the process lifetime."""
    global _mutex_handle
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = k32.CreateMutexW(None, False, name)
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return False
        _mutex_handle = handle
        return True
    except Exception:  # noqa: BLE001 - no windll (not Windows): allow
        return True


def menu_labels(with_reload):
    """The visible menu entries, in order."""
    return ["Open"] + (["Reload"] if with_reload else []) + ["Quit"]


def start(port, on_quit, log=print, fetch=fetch_state, on_reload=None):
    """Start the tray in a daemon thread. False (and a log line) when unavailable or already running."""
    try:
        import pystray
    except ImportError:
        log("Tray icon skipped: pystray and Pillow are not installed (pip install pystray pillow).")
        return False
    if not acquire_mutex():
        log("Tray icon skipped: a DoraDeck tray is already running.")
        return False
    url = f"http://localhost:{port}/"
    state = {"payload": None}

    def open_page(icon=None, item=None):
        webbrowser.open(url)

    def quit_item(icon=None, item=None):
        icon.visible = False
        icon.stop()
        on_quit()

    def reload_item(icon=None, item=None):
        icon.visible = False
        icon.stop()
        on_reload()

    items = [pystray.MenuItem("Open", open_page)]
    if on_reload:
        items.append(pystray.MenuItem("Reload", reload_item))
    items += [pystray.MenuItem("", make_double_click_handler(open_page), default=True, visible=False),
              pystray.MenuItem("Quit", quit_item)]
    menu = pystray.Menu(*items)
    icon = pystray.Icon("DoraDeck", app_icon.render("OFFLINE", 64, bare=True), "DoraDeck", menu)
    tray_identity.apply_guid(icon, tray_identity.TRAY_GUID, log=log)
    stop = threading.Event()

    def refresh():
        while not stop.is_set():
            state["payload"] = fetch(port)
            icon.icon = app_icon.render(app_icon.verdict(state["payload"]), 64, bare=True)
            icon.title = tooltip(state["payload"])
            stop.wait(REFRESH_SECONDS)

    def runner():
        try:
            icon.run(setup=lambda i: (setattr(i, "visible", True), threading.Thread(target=refresh, daemon=True).start()))
        except Exception as exc:  # noqa: BLE001
            log(f"Tray icon stopped: {type(exc).__name__}: {exc}")
        finally:
            stop.set()

    threading.Thread(target=runner, name="doradeck-tray", daemon=True).start()
    log("Tray icon started.")
    return True
