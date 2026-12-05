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
