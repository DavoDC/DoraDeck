"""Tray logic that needs no tray: double click handling, status text, opt-out."""
import tray


def test_one_click_opens_nothing_two_quick_clicks_open_once():
    opened, now = [], [0.0]
    click = tray.make_double_click_handler(lambda: opened.append(1), clock=lambda: now[0])
    click()
    assert opened == []
    now[0] = 0.3
    click()
    assert opened == [1]
    now[0] = 0.4
    click()                      # a third click starts a new pair, it does not open again
    assert opened == [1]


def test_two_slow_clicks_open_nothing():
    opened, now = [], [0.0]
    click = tray.make_double_click_handler(lambda: opened.append(1), clock=lambda: now[0])
    click()
    now[0] = 2.0
    click()
    assert opened == []


def test_status_text_from_payload():
    assert "offline" in tray.status_text(None)
    live = {"ok": True, "offline": False, "robot": {"state": "docked", "battery": 100}}
    assert tray.status_text(live) == "Dora docked, battery 100%"
    assert tray.tooltip(live).startswith("DoraDeck: ")


def test_opt_out_env():
    assert tray.requested({}) is True
    assert tray.requested({"DORADECK_NO_TRAY": "1"}) is False


def test_menu_has_open_and_quit_but_open_is_never_the_default():
    import inspect
    src = inspect.getsource(tray.start)
    assert 'MenuItem("Open", open_page)' in src and "default=True" in src
    assert src.count("default=True") == 1 and "visible=False" in src


def test_menu_has_reload_between_open_and_quit_when_wired():
    assert tray.menu_labels(True) == ["Open", "Reload", "Quit"]
    assert tray.menu_labels(False) == ["Open", "Quit"]


def test_fetch_state_reads_json_from_a_local_server_and_returns_none_on_failure():
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"ok": 1}).encode() if self.path == "/api/state" else b"not json"
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    # poll_interval: serve_forever wakes every 0.5s by default, and shutdown() waits for that wake-up.
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        assert tray.fetch_state(srv.server_port, timeout=3) == {"ok": 1}
    finally:
        srv.shutdown()
        srv.server_close()
    # A closed port on loopback makes the client wait out its timeout, so keep that timeout short.
    assert tray.fetch_state(srv.server_port, timeout=0.2) is None  # nothing listens any more


def test_second_acquire_of_the_same_mutex_is_refused():
    import sys
    import uuid
    if sys.platform != "win32":
        return
    name = "DoraDeckTest-" + uuid.uuid4().hex
    old = tray._mutex_handle
    try:
        assert tray.acquire_mutex(name) is True
        assert tray.acquire_mutex(name) is False
    finally:
        tray._mutex_handle = old
