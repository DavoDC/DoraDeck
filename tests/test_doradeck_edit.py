"""The editor server: separate from the read-only viewer. Writes only through a faked transport here."""
import json
import re
import socket
import threading
import time
import types
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

import pytest

import doradeck_edit as ed

FIXTURE = Path(__file__).parent / "fixtures" / "ha_state_sample.json"
SETTINGS = {"url": "http://127.0.0.1:1", "token": "test-token-XYZ-123", "entity": "vacuum.dora_l40"}


class FakeTransport:
    def __init__(self, enabled):
        self.ENABLED = enabled
        self.sent = []
        self.state = None
        self.live = None  # what the robot itself holds before any send; None means read() fails (HA fallback)

    def send(self, value):
        self.sent.append(value)

    def delete(self, task_id):
        raise AssertionError("omit mode must not call the delete action")

    def read(self):
        if self.sent:
            return self.sent[-1]
        if self.live is None:
            raise RuntimeError("robot read unavailable")
        return self.live


def start(tmp_path, fixture=None, transport=None):
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, fixture, transport=transport, snapshot_dir=tmp_path,
                         loader=lambda: json.loads(FIXTURE.read_text("utf-8")), log_dir=tmp_path)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


@pytest.fixture
def srv(tmp_path):
    s = start(tmp_path, fixture=str(FIXTURE), transport=FakeTransport(False))
    yield s
    s.shutdown()
    s.server_close()


def call(s, method, path, body=None, headers=None, host=None):
    port = s.server_address[1]
    h = {"Host": host or f"localhost:{port}"}
    h.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


def rcall(s, method, path, body=None, headers=None, host=None):
    """A robot-bound edit the way the page sends it: preview first (gets the plan_id), then the confirmed call."""
    status, hdrs, out = call(s, method, path, dict(body or {}, preview=True), headers, host)
    if status != 200:
        return status, hdrs, out
    return call(s, method, path, dict(body or {}, plan_id=json.loads(out)["plan_id"]), headers, host)


def csrf_of(s):
    status, headers, body = call(s, "GET", "/")
    assert status == 200
    return re.search(r'name="csrf" content="([^"]+)"', body).group(1)


def test_page_has_nonce_csp_and_a_csrf_token(srv):
    status, headers, body = call(srv, "GET", "/")
    nonce = re.search(r"script-src 'nonce-([^']+)'", headers["Content-Security-Policy"]).group(1)
    assert f'nonce="{nonce}"' in body
    assert "connect-src 'self'" in headers["Content-Security-Policy"]
    assert "SECRET" not in body and SETTINGS["token"] not in body


def test_wrong_host_is_refused(srv):
    assert call(srv, "GET", "/", host="evil.example:80")[0] == 403
    assert call(srv, "GET", "/api/state", host="evil.example:80")[0] == 403


def test_state_lists_rooms_tasks_and_robot(srv):
    status, _, body = call(srv, "GET", "/api/state")
    d = json.loads(body)
    assert status == 200 and d["ok"] is True
    assert {"id": 2, "name": "Zone A"} in d["rooms"]
    assert d["tasks"] and d["writes_enabled"] is False
    assert d["write_block"]


def test_plan_returns_the_weekly_draft_or_the_missing_rooms(srv):
    d = json.loads(call(srv, "GET", "/api/plan")[2])
    assert d["missing"]  # the fixture has only five rooms


def test_preview_needs_csrf(srv):
    assert call(srv, "POST", "/api/preview", {"adds": [], "edits": [], "deletes": []})[0] == 403


def test_preview_validates_a_draft(srv):
    tok = csrf_of(srv)
    body = {"adds": [{"days": ["Mon"], "time": "13:00", "rooms": [2, 11]}], "edits": [], "deletes": []}
    status, _, out = call(srv, "POST", "/api/preview", body, {"X-CSRF": tok})
    d = json.loads(out)
    assert status == 200 and d["ok"] is True and d["new_tasks"][0]["room_names"] == ["Zone A", "Zone D"]


DRAFT = {"adds": [{"days": ["Mon"], "time": "13:00", "rooms": [2, 11]}], "edits": [], "deletes": []}


def reviewed(s, draft=None, tok=None):
    """Preview the draft (the review step) and return (token, plan_id)."""
    tok = tok or csrf_of(s)
    pv = json.loads(call(s, "POST", "/api/preview", draft or DRAFT, {"X-CSRF": tok})[2])
    return tok, pv.get("plan_id")


def test_preview_returns_a_plan_id(srv):
    _, pid = reviewed(srv)
    assert pid and len(pid) >= 16


def test_apply_is_refused_while_writes_are_disabled(srv):
    tok, pid = reviewed(srv)
    status, _, out = call(srv, "POST", "/api/apply", dict(DRAFT, confirm=True, plan_id=pid), {"X-CSRF": tok})
    assert status == 403 and srv.RequestHandlerClass.transport.sent == []


def test_apply_needs_csrf_confirm_and_a_reviewed_plan(tmp_path):
    s = start(tmp_path, transport=FakeTransport(True))
    try:
        tok, pid = reviewed(s)
        assert call(s, "POST", "/api/apply", dict(DRAFT, confirm=True, plan_id=pid))[0] == 403           # no csrf
        assert call(s, "POST", "/api/apply", dict(DRAFT, plan_id=pid), {"X-CSRF": tok})[0] == 400         # no confirm
        assert call(s, "POST", "/api/apply", dict(DRAFT, confirm=True), {"X-CSRF": tok})[0] == 400        # no plan_id
        assert call(s, "POST", "/api/apply", dict(DRAFT, confirm=True, plan_id="nope" * 8),
                    {"X-CSRF": tok})[0] == 400                                                             # never reviewed
        assert s.RequestHandlerClass.transport.sent == []
    finally:
        s.shutdown()
        s.server_close()


def test_apply_recomputes_the_strings_server_side_and_sends_one_write(tmp_path):
    t = FakeTransport(True)
    t.live = ROBOT4  # the robot read works: a write is only ever built from the robot's own list
    s = start(tmp_path, transport=t)
    try:
        tok, pid = reviewed(s)
        body = dict(DRAFT, confirm=True, plan_id=pid, strings=["99-1-13:00-1111111-1-1-0-0-1"])
        status, _, out = call(s, "POST", "/api/apply", body, {"X-CSRF": tok})
        d = json.loads(out)
        assert status == 200 and d["verified"] is True
        assert len(t.sent) == 1 and "99-1-13:00" not in t.sent[0]  # client strings are ignored
        assert len(list(tmp_path.glob("snapshot-*.txt"))) == 1
    finally:
        s.shutdown()
        s.server_close()


def test_plan_id_is_single_use(tmp_path):
    t = FakeTransport(True)
    t.live = ROBOT4  # the robot read works, so the first apply really sends
    s = start(tmp_path, transport=t)
    try:
        tok, pid = reviewed(s)
        body = dict(DRAFT, confirm=True, plan_id=pid)
        assert call(s, "POST", "/api/apply", body, {"X-CSRF": tok})[0] == 200
        assert call(s, "POST", "/api/apply", body, {"X-CSRF": tok})[0] == 400
        assert len(t.sent) == 1
    finally:
        s.shutdown()
        s.server_close()


def test_plan_id_belongs_to_the_reviewed_draft(tmp_path):
    t = FakeTransport(True)
    s = start(tmp_path, transport=t)
    try:
        tok, pid = reviewed(s)
        other = {"adds": [{"days": ["Tue"], "time": "13:00", "rooms": [2]}], "edits": [], "deletes": []}
        assert call(s, "POST", "/api/apply", dict(other, confirm=True, plan_id=pid), {"X-CSRF": tok})[0] == 409
        assert t.sent == []
    finally:
        s.shutdown()
        s.server_close()


def test_a_second_write_while_one_runs_is_refused(tmp_path):
    t = FakeTransport(True)
    s = start(tmp_path, transport=t)
    try:
        tok, pid = reviewed(s)
        assert s.RequestHandlerClass.write_lock.acquire(blocking=False)
        try:
            assert call(s, "POST", "/api/apply", dict(DRAFT, confirm=True, plan_id=pid), {"X-CSRF": tok})[0] == 409
        finally:
            s.RequestHandlerClass.write_lock.release()
        assert t.sent == []
    finally:
        s.shutdown()
        s.server_close()


def test_apply_refused_in_fixture_mode_even_when_enabled(tmp_path):
    t = FakeTransport(True)
    s = start(tmp_path, fixture=str(FIXTURE), transport=t)
    try:
        tok, pid = reviewed(s)
        assert call(s, "POST", "/api/apply", dict(DRAFT, confirm=True, plan_id=pid), {"X-CSRF": tok})[0] == 403
        assert t.sent == []
    finally:
        s.shutdown()
        s.server_close()


def test_apply_refused_when_robot_offline(tmp_path):
    t = FakeTransport(True)
    off = json.loads(FIXTURE.read_text("utf-8"))
    off["state"] = "unavailable"
    s = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=t, snapshot_dir=tmp_path, loader=lambda: off,
                       log_dir=tmp_path)
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        tok, pid = reviewed(s)
        assert call(s, "POST", "/api/apply", dict(DRAFT, confirm=True, plan_id=pid), {"X-CSRF": tok})[0] == 409
        assert t.sent == []
    finally:
        s.shutdown()
        s.server_close()


def test_state_has_schema_build_and_boot_id(srv):
    d = json.loads(call(srv, "GET", "/api/state")[2])
    assert d["schema"] == 1 and d["poll_interval"] > 0 and d["max_tasks"] == 10
    assert d["build"]["boot_id"] and d["build"]["started_at"]
    b = json.loads(call(srv, "GET", "/api/build")[2])
    assert b["boot_id"] == d["build"]["boot_id"] and b["repo"] == "DoraDeck" and "dirty" in b


def test_page_markup_never_uses_innerhtml_or_inline_handlers():
    ui = ed.UI_FILE.read_text("utf-8")
    assert "innerHTML" not in ui and "outerHTML" not in ui and "insertAdjacentHTML" not in ui
    assert "document.write" not in ui and not re.search(r"\son[a-z]+=", ui) and "eval(" not in ui


def test_ui_log_endpoint_needs_csrf_and_is_capped(srv, tmp_path):
    assert call(srv, "POST", "/__log", {"msg": "x"})[0] == 403
    tok = csrf_of(srv)
    assert call(srv, "POST", "/__log", {"msg": "boom"}, {"X-CSRF": tok})[0] == 204


def test_a_client_hanging_up_mid_response_logs_no_traceback(srv, capsys):
    try:
        raise ConnectionAbortedError("client went away")
    except ConnectionAbortedError:
        srv.handle_error(None, ("127.0.0.1", 1))
    try:
        raise ValueError("a real bug")
    except ValueError:
        srv.handle_error(None, ("127.0.0.1", 1))
    err = capsys.readouterr().err
    assert "client went away" not in err and "a real bug" in err


def test_favicon_is_served_as_an_icon_with_img_src_allowed(srv):
    status, headers, _ = call(srv, "GET", "/favicon.ico")
    assert status == 200 and headers["Content-Type"] == "image/x-icon"
    assert "img-src 'self'" in headers["Content-Security-Policy"]
    assert 'rel="icon"' in call(srv, "GET", "/")[2]


def test_bad_origin_is_refused_on_post(srv):
    tok = csrf_of(srv)
    status, _, _ = call(srv, "POST", "/api/preview", {"adds": [], "edits": [], "deletes": []},
                        {"X-CSRF": tok, "Origin": "http://evil.example"})
    assert status == 403


PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + (900).to_bytes(4, "big") + (700).to_bytes(4, "big") + b"rest"
CAMERA = {"calibration_points": [{"vacuum": {"x": 0, "y": 0}, "map": {"x": 454, "y": 898}},
                                 {"vacuum": {"x": 1000, "y": 0}, "map": {"x": 454, "y": 978}},
                                 {"vacuum": {"x": 0, "y": 1000}, "map": {"x": 534, "y": 898}}],
          "rooms": {"2": {"room_id": 2, "name": "Zone A", "x0": -700, "y0": 3650, "x1": 2700, "y1": 6500}}}


def start_with_map(tmp_path, source):
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=FakeTransport(False), snapshot_dir=tmp_path,
                         loader=lambda: json.loads(FIXTURE.read_text("utf-8")), log_dir=tmp_path, map_source=source)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


def test_api_map_gives_room_boxes_and_image_size_and_png_is_served(tmp_path):
    s = start_with_map(tmp_path, lambda: (CAMERA, PNG))
    try:
        status, _, body = call(s, "GET", "/api/map")
        m = json.loads(body)
        assert status == 200 and m["available"] and (m["w"], m["h"]) == (900, 700)
        assert m["rooms"][0]["name"] == "Zone A"
        port = s.server_address[1]
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/map.png", headers={"Host": f"localhost:{port}"})
        with urllib.request.urlopen(req, timeout=5) as r:
            assert r.status == 200 and r.headers["Content-Type"] == "image/png" and r.read() == PNG
    finally:
        s.shutdown()
        s.server_close()


def test_api_map_says_unavailable_in_plain_words_when_the_source_fails(tmp_path):
    def boom():
        raise OSError("connection refused")
    s = start_with_map(tmp_path, boom)
    try:
        status, _, body = call(s, "GET", "/api/map")
        m = json.loads(body)
        assert status == 200 and m["available"] is False and "map" in m["message"].lower()
        assert "connection refused" not in m["message"]
        assert call(s, "GET", "/api/map.png")[0] == 404
    finally:
        s.shutdown()
        s.server_close()


def test_map_source_is_cached_so_the_slow_render_is_not_repeated(tmp_path):
    calls = []

    def src():
        calls.append(1)
        return CAMERA, PNG
    s = start_with_map(tmp_path, ed.cached(src, ttl=60))
    try:
        call(s, "GET", "/api/map")
        call(s, "GET", "/api/map")
        assert len(calls) == 1
    finally:
        s.shutdown()
        s.server_close()


def start_cached(tmp_path, loader, map_source=None):
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=FakeTransport(True), snapshot_dir=tmp_path,
                         loader=loader, log_dir=tmp_path, map_source=map_source, cache_dir=tmp_path / "cache")
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


def test_offline_robot_serves_the_last_saved_state_read_only_and_dated(tmp_path):
    live = json.loads(FIXTURE.read_text("utf-8"))
    box = {"state": live}

    def loader():
        if box["state"] is None:
            raise ed.web.SourceError("cannot reach Home Assistant")
        return box["state"]

    s = start_cached(tmp_path, loader)
    try:
        _, _, body = call(s, "GET", "/api/state")
        first = json.loads(body)
        assert first["stale"] is False and first["tasks"]
        box["state"] = dict(live, state="unavailable")  # offline reading, then no reading at all
        for gone in (box["state"], None):
            box["state"] = gone
            status, _, body = call(s, "GET", "/api/state")
            p = json.loads(body)
            assert status == 200 and p["stale"] is True and p["stale_at"] and p["offline"] is True
            assert [t["id"] for t in p["tasks"]] == [t["id"] for t in first["tasks"]]
            assert p["writes_enabled"] is False and "last saved" in p["write_block"].lower()
        # a send is judged on the LIVE read, never the saved one
        csrf = csrf_of(s)
        status, _, body = call(s, "POST", "/api/apply", {"confirm": True, "plan_id": "x"}, headers={"X-CSRF": csrf})
        assert status == 503 and s.RequestHandlerClass.transport.sent == []
    finally:
        s.shutdown()
        s.server_close()


def test_no_saved_state_and_offline_is_still_an_honest_error(tmp_path):
    def loader():
        raise ed.web.SourceError("cannot reach Home Assistant")

    s = start_cached(tmp_path, loader)
    try:
        status, _, body = call(s, "GET", "/api/state")
        assert status == 503
    finally:
        s.shutdown()
        s.server_close()


def test_map_falls_back_to_the_last_saved_map_when_the_robot_gives_no_layout(tmp_path):
    seq = [(CAMERA, PNG), ({"rooms": {}}, PNG[:-4] + b"zzzz")]
    s = start_cached(tmp_path, lambda: json.loads(FIXTURE.read_text("utf-8")), map_source=None)
    s.RequestHandlerClass.map_source = staticmethod(ed.remembered(lambda: seq.pop(0), tmp_path / "cache"))
    try:
        _, _, body = call(s, "GET", "/api/map")
        assert json.loads(body)["rooms"] and "stale_at" not in json.loads(body)
        _, _, body = call(s, "GET", "/api/map")
        m = json.loads(body)
        assert m["rooms"][0]["name"] == "Zone A" and m["stale_at"]
    finally:
        s.shutdown()
        s.server_close()


def _offline():
    raise OSError("offline")


def test_a_crash_between_the_map_writes_never_shows_new_boxes_over_an_old_image(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    new_png = PNG[:-4] + b"newx"
    new_cam = json.loads(json.dumps(CAMERA))
    new_cam["rooms"]["2"]["name"] = "Zone B"
    ed.remembered(lambda: (CAMERA, PNG), cache)()  # the old pair is saved
    real_put = ed._cache_put

    def fail_on_png(folder, name, data):
        if name == "map.png":
            raise PermissionError("map.png is locked")
        real_put(folder, name, data)
    monkeypatch.setattr(ed, "_cache_put", fail_on_png)
    with pytest.raises(PermissionError):
        ed.remembered(lambda: (new_cam, new_png), cache)()  # map.json is new, map.png is still old
    monkeypatch.undo()
    with pytest.raises(OSError):  # the mismatched pair is refused, as when no cache exists
        ed.remembered(_offline, cache)()


def test_a_pair_saved_before_the_hash_still_loads(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "map.json").write_text(json.dumps({"saved_at": "2026-12-01T10:00:00", "attrs": CAMERA}), encoding="utf-8")
    (cache / "map.png").write_bytes(PNG)
    attrs, png, saved_at = ed.remembered(_offline, cache)()
    assert attrs == CAMERA and png == PNG and saved_at == "2026-12-01T10:00:00"


def test_a_pair_with_a_matching_hash_still_loads_when_the_robot_is_quiet(tmp_path):
    cache = tmp_path / "cache"
    ed.remembered(lambda: (CAMERA, PNG), cache)()
    attrs, png = ed.remembered(_offline, cache)()[:2]
    assert attrs == CAMERA and png == PNG


def test_clear_order_is_refused_while_writes_are_disabled_and_needs_csrf(tmp_path):
    s = start(tmp_path, transport=FakeTransport(False))
    try:
        tok = csrf_of(s)
        assert call(s, "POST", "/api/clear-order", {"preview": True})[0] == 403                      # no csrf
        assert call(s, "POST", "/api/clear-order", {"preview": True}, {"X-CSRF": tok})[0] == 403     # writes off
    finally:
        s.shutdown()
        s.server_close()


def test_clear_order_is_refused_without_a_valid_plan_id_and_the_robot_is_untouched(tmp_path):
    s = start(tmp_path, transport=FakeTransport(True))
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append(b))
    try:
        tok = csrf_of(s)
        assert call(s, "POST", "/api/clear-order", {}, {"X-CSRF": tok})[0] == 400                        # no plan
        assert call(s, "POST", "/api/clear-order", {"confirm": True}, {"X-CSRF": tok})[0] == 400         # a bare confirm is not enough
        assert call(s, "POST", "/api/clear-order", {"plan_id": "made-up"}, {"X-CSRF": tok})[0] == 400    # an id nobody issued
        assert posted == []
    finally:
        s.shutdown()
        s.server_close()


def test_clear_order_works_once_with_its_preview_plan_id_then_the_id_is_spent(tmp_path):
    s = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=FakeTransport(True), snapshot_dir=tmp_path,
                       loader=lambda: json.loads(FIXTURE.read_text("utf-8")), log_dir=tmp_path,
                       map_source=lambda: (CAMERA, PNG))  # a readable map: an unreadable one now refuses with 409
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append(b))
    try:
        tok = csrf_of(s)
        status, _, out = call(s, "POST", "/api/clear-order", {"preview": True}, {"X-CSRF": tok})
        assert status == 200 and posted == []
        pv = json.loads(out)
        assert pv["preview"] is True and "order" in pv["summary"] and pv["plan_id"]
        status, _, out = call(s, "POST", "/api/clear-order", {"plan_id": pv["plan_id"]}, {"X-CSRF": tok})
        assert status == 200 and json.loads(out)["cleared"] is True
        assert posted == [{"entity_id": "vacuum.dora_l40", "cleaning_sequence": []}]
        assert call(s, "POST", "/api/clear-order", {"plan_id": pv["plan_id"]}, {"X-CSRF": tok})[0] == 400  # single use
        assert len(posted) == 1
    finally:
        s.shutdown()
        s.server_close()


def test_clear_order_plan_id_from_another_page_is_refused(tmp_path):
    old = start(tmp_path, transport=FakeTransport(True))
    try:
        old_tok = csrf_of(old)
        _, _, out = call(old, "POST", "/api/clear-order", {"preview": True}, {"X-CSRF": old_tok})
        stale_plan = json.loads(out)["plan_id"]
    finally:
        old.shutdown()
        old.server_close()
    s = start(tmp_path, transport=FakeTransport(True))
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append(b))
    try:
        tok = csrf_of(s)
        assert call(s, "POST", "/api/clear-order", {"plan_id": stale_plan}, {"X-CSRF": tok})[0] == 400
        assert posted == []
    finally:
        s.shutdown()
        s.server_close()


def test_set_room_cleaning_sends_only_the_given_values_and_reports_a_refusal():
    import dreame_write as dw
    sent = []
    cfg = {"entity": "vacuum.dora_l40"}
    assert dw.set_room_cleaning(cfg, 7, suction=0, post=lambda p, b: sent.append((p, b)))["sent"] is True
    assert sent == [(dw.ROOM_SERVICE, {"entity_id": "vacuum.dora_l40", "segment_id": [7], "suction_level": [0], "repeats": [1]})]
    sent.clear()
    dw.set_room_cleaning(cfg, 7, suction=3, cycles=2, post=lambda p, b: sent.append(b))
    assert sent == [{"entity_id": "vacuum.dora_l40", "segment_id": [7], "suction_level": [3], "repeats": [2]}]
    assert dw.set_room_cleaning(cfg, 7, post=lambda p, b: sent.append(b)) == {"sent": False} and len(sent) == 1

    def boom(p, b):
        raise OSError("down")
    try:
        dw.set_room_cleaning(cfg, 7, suction=1, post=boom)
        assert False, "a failed call must raise"
    except dw.WriteRefused as e:
        assert "Saved in DoraDeck" in str(e) and "OSError" in e.detail


def test_set_room_cleaning_refuses_every_mode_but_vac_before_any_post():
    import dreame_write as dw
    sent = []
    cfg = {"entity": "vacuum.dora_l40"}
    for bad in (1, 2, 3, -1, 4, True, False, "0", 0.0):
        with pytest.raises(dw.WriteRefused, match="DoraDeck only moves rooms toward Vac."):
            dw.set_room_cleaning(cfg, 7, suction=1, cycles=1, post=lambda p, b: sent.append(b), cleaning_mode=bad)
    assert sent == []


def test_set_room_cleaning_mode_zero_sends_vac_with_the_given_suction_and_passes():
    import dreame_write as dw
    sent = []
    cfg = {"entity": "vacuum.dora_l40"}
    assert dw.set_room_cleaning(cfg, 7, suction=2, cycles=3, post=lambda p, b: sent.append((p, b)), cleaning_mode=0)["sent"] is True
    assert sent == [(dw.ROOM_SERVICE, {"entity_id": "vacuum.dora_l40", "segment_id": [7], "suction_level": [2],
                                       "repeats": [3], "cleaning_mode": [0]})]


def test_set_room_cleaning_mode_is_refused_when_suction_or_passes_are_unknown():
    import dreame_write as dw
    sent = []
    cfg = {"entity": "vacuum.dora_l40"}
    for su, cy in ((None, 1), (1, None), (None, None)):
        with pytest.raises(dw.WriteRefused, match="Current suction and passes are unknown, so the mode was not sent."):
            dw.set_room_cleaning(cfg, 7, su, cy, post=lambda p, b: sent.append(b), cleaning_mode=0)
    assert sent == []


def start_mode(tmp_path, monkeypatch, offline=False, settings_pair=(2, 1)):
    import planner
    monkeypatch.setattr(planner, "load_config", lambda *a, **k: {"room_settings": {"Zone A": settings_pair}})
    state = json.loads(FIXTURE.read_text("utf-8"))
    if offline:
        state["state"] = "unavailable"
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=FakeTransport(True), snapshot_dir=tmp_path,
                         loader=lambda: state, log_dir=tmp_path, map_source=lambda: (CAMERA, PNG))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


def test_room_edit_mode_accepts_only_vac_and_sends_one_call_with_the_saved_values(tmp_path, monkeypatch):
    s = start_mode(tmp_path, monkeypatch)
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        tok = csrf_of(s)
        for bad in (1, 2, 3, None):
            status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "mode", "value": bad}, {"X-CSRF": tok})
            assert status == 400 and json.loads(out)["error"] == "DoraDeck can only set a room to Vac."
        assert posted == []
        status, _, out = rcall(s, "POST", "/api/room-edit?map=" + SAVED_KEY, {"room": "Zone A", "field": "mode", "value": 0}, {"X-CSRF": tok})
        assert status == 409 and posted == []
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "mode", "value": 0}, {"X-CSRF": tok})
        assert status == 200 and json.loads(out)["mode"] == 0
        assert posted == [(ed.dw.ROOM_SERVICE, {"entity_id": "vacuum.dora_l40", "segment_id": [2], "suction_level": [2],
                                                "repeats": [1], "cleaning_mode": [0]})]
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_mode_refused_when_offline_or_passes_unknown(tmp_path, monkeypatch):
    s = start_mode(tmp_path, monkeypatch, offline=True)
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append(b))
    try:
        tok = csrf_of(s)
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "mode", "value": 0}, {"X-CSRF": tok})
        assert status == 409 and "offline" in json.loads(out)["error"] and posted == []
    finally:
        s.shutdown()
        s.server_close()
    s = start_mode(tmp_path, monkeypatch, settings_pair=(None, None))
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append(b))
    try:
        tok = csrf_of(s)
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "mode", "value": 0}, {"X-CSRF": tok})
        assert status == 409 and "Current suction and passes are unknown" in json.loads(out)["error"] and posted == []
    finally:
        s.shutdown()
        s.server_close()


def test_room_table_rows_carry_area_minutes_plan_settings_and_map_order():
    import edit_core as ec
    cam = {"rooms": {"1": {"name": "Zone A", "order": 3, "visibility": "Visible"},
                     "2": {"name": "Zone C", "order": 0, "visibility": "Hidden"},
                     "3": {"name": "Zone B", "visibility": "Visible"}}}
    an = {"areas": {"Zone A": {"m2": 8.5, "rough": False}, "Zone B": {"m2": 1.5, "rough": True}}, "room_minutes": {"Zone A": 18.3, "Zone B": 3.2}}
    rows = ec.room_table(cam, an, {"Zone A": (2, 1)})
    assert [r["name"] for r in rows] == ["Zone A", "Zone B"]  # hidden room left out, sorted by name
    k = rows[0]
    assert (k["m2"], k["minutes"], k["suction"], k["cycles"], k["order"]) == (8.5, 18.3, "Intense", 1, 3)
    assert rows[1]["rough"] and rows[1]["suction"] is None and rows[1]["order"] is None
    assert ec.room_table(cam)[0]["m2"] is None  # no analysis, still a table


def test_watch_source_fires_once_when_a_source_file_changes(tmp_path):
    import os
    import threading
    import doradeck_edit as de
    (tmp_path / "a.py").write_text("x = 1")
    hit = threading.Event()
    threading.Thread(target=de.watch_source, args=(hit.set, 0.05, tmp_path), daemon=True).start()
    assert not hit.wait(0.3)
    os.utime(tmp_path / "a.py", ns=(1, 1))
    assert hit.wait(2)


# --- read-only multi-floor viewer: every saved floor camera, GET only -------------------------------------------

MAPS_STATES = [
    {"entity_id": "vacuum.dora_l40", "state": "docked", "attributes": {"selected_map": "MapA"}},
    {"entity_id": "camera.dora_l40_map", "state": "2026-12-06T10:00:00", "attributes": {"friendly_name": "Dora L40 Map"}},
    {"entity_id": "camera.dora_l40_saved_map_loft", "state": "2026-11-01T09:00:00",
     "attributes": {"friendly_name": "Saved Map Zone M"}},
    {"entity_id": "camera.dora_l40_saved_map_annex", "state": "2026-10-02T09:00:00",
     "attributes": {"friendly_name": "Saved Map Annex"}},
]
SAVED_KEY = "camera.dora_l40_saved_map_loft"
MAPS = [{"key": "current", "name": "MapA", "active": True}, {"key": SAVED_KEY, "name": "Zone M", "active": False}]


def start_maps(tmp_path, maps_source, saved_source, map_source=None, cache_dir=None):
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=FakeTransport(False), snapshot_dir=tmp_path,
                         loader=lambda: json.loads(FIXTURE.read_text("utf-8")), log_dir=tmp_path,
                         map_source=map_source or (lambda: (CAMERA, PNG)), maps_source=maps_source,
                         saved_source=saved_source, cache_dir=cache_dir)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


def fetch_bytes(s, path):
    port = s.server_address[1]
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Host": f"localhost:{port}"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, r.headers["Content-Type"], r.read()


def test_list_maps_is_the_active_floor_plus_each_saved_floor_from_one_get(monkeypatch):
    calls = []
    monkeypatch.setattr(ed.ds, "ha_get", lambda path, settings: calls.append(path) or MAPS_STATES)
    assert ed.list_maps(SETTINGS) == [
        {"key": "current", "name": "MapA", "active": True},
        {"key": "camera.dora_l40_saved_map_annex", "name": "Annex", "active": False, "map_id": None},
        {"key": "camera.dora_l40_saved_map_loft", "name": "Zone M", "active": False, "map_id": None}]
    assert calls == ["/api/states"]


def test_a_saved_floor_named_like_the_active_one_is_dropped(monkeypatch):
    extra = {"entity_id": "camera.dora_l40_saved_map_copy", "state": "2026-09-01T09:00:00",
             "attributes": {"friendly_name": "Saved Map MapA"}}
    monkeypatch.setattr(ed.ds, "ha_get", lambda path, settings: MAPS_STATES + [extra])
    names = [m["name"] for m in ed.list_maps(SETTINGS)]
    assert names == ["MapA", "Annex", "Zone M"]


def test_no_saved_cameras_means_only_the_current_floor(monkeypatch):
    states = [s for s in MAPS_STATES if "saved_map" not in s["entity_id"]]
    states.append({"entity_id": "sensor.saved_map_count", "state": "2", "attributes": {"friendly_name": "Saved Map Count"}})
    monkeypatch.setattr(ed.ds, "ha_get", lambda path, settings: states)
    assert ed.list_maps(SETTINGS) == [{"key": "current", "name": "MapA", "active": True}]
    no_selection = [{"entity_id": "vacuum.dora_l40", "state": "docked", "attributes": {}}]
    monkeypatch.setattr(ed.ds, "ha_get", lambda path, settings: no_selection)
    assert ed.list_maps(SETTINGS) == [{"key": "current", "name": "Current map", "active": True}]


def test_api_maps_lists_every_floor(tmp_path):
    s = start_maps(tmp_path, lambda: MAPS, lambda k: (CAMERA, PNG))
    try:
        status, _, body = call(s, "GET", "/api/maps")
        assert status == 200 and json.loads(body) == {"maps": MAPS}
        assert SETTINGS["token"] not in body
    finally:
        s.shutdown()
        s.server_close()


def test_api_maps_in_fixture_mode_lists_only_the_current_floor(srv):
    d = json.loads(call(srv, "GET", "/api/maps")[2])
    assert [m["key"] for m in d["maps"]] == ["current"] and d["maps"][0]["active"] is True


def test_api_maps_falls_back_to_the_current_floor_when_home_assistant_fails(tmp_path):
    def boom():
        raise OSError("connection refused")
    s = start_maps(tmp_path, boom, lambda k: (CAMERA, PNG))
    try:
        status, _, body = call(s, "GET", "/api/maps")
        assert status == 200 and [m["key"] for m in json.loads(body)["maps"]] == ["current"]
        assert "connection refused" not in body
    finally:
        s.shutdown()
        s.server_close()


def test_a_floor_key_nobody_listed_is_refused_with_404(tmp_path):
    seen = []

    def saved(k):
        seen.append(k)
        return CAMERA, PNG
    s = start_maps(tmp_path, lambda: MAPS, saved)
    try:
        for bad in ("camera.dora_l40_map", "camera.dora_l40_saved_map_annex", "sensor.anything"):
            assert call(s, "GET", "/api/map?map=" + bad)[0] == 404
            assert call(s, "GET", "/api/map.png?map=" + bad)[0] == 404
        assert seen == []  # never asked Home Assistant for an entity nobody listed
    finally:
        s.shutdown()
        s.server_close()


def test_key_current_is_exactly_todays_map(tmp_path):
    seen = []
    s = start_maps(tmp_path, lambda: MAPS, lambda k: seen.append(k) or (CAMERA, PNG))
    try:
        plain = call(s, "GET", "/api/map")
        keyed = call(s, "GET", "/api/map?map=current")
        assert plain[0] == keyed[0] == 200 and plain[2] == keyed[2]
        assert seen == []
    finally:
        s.shutdown()
        s.server_close()


def test_a_listed_saved_floor_gives_its_rooms_and_its_own_png(tmp_path):
    seen = []

    def saved(k):
        seen.append(k)
        return CAMERA, PNG
    s = start_maps(tmp_path, lambda: MAPS, saved)
    try:
        m = json.loads(call(s, "GET", "/api/map?map=" + SAVED_KEY)[2])
        assert m["available"] and m["rooms"][0]["name"] == "Zone A" and (m["w"], m["h"]) == (900, 700)
        status, ctype, png = fetch_bytes(s, "/api/map.png?map=" + SAVED_KEY)
        assert status == 200 and ctype == "image/png" and png == PNG
        assert set(seen) == {SAVED_KEY}
    finally:
        s.shutdown()
        s.server_close()


DOCK = {"x": 1200, "y": 3400}
OLD_PNG = PNG[:-4] + b"oldx"


def _seed_loft(cache, pic, hashed_from, dock=DOCK):
    """A saved Zone M floor: its json carries the hash of hashed_from, and the picture on disk is pic."""
    cache.mkdir(exist_ok=True)
    meta = {"saved_at": "2026-11-01T09:00:00", "attrs": dict(CAMERA, charger_position=dock),
            "png_sha256": ed.planner.png_sha256(hashed_from)}
    (cache / "floor-zone-m.json").write_text(json.dumps(meta), encoding="utf-8")
    (cache / "floor-zone-m.png").write_bytes(pic)


def test_a_saved_floor_pair_with_another_picture_gives_no_dock(tmp_path):
    cache = tmp_path / "cache"
    _seed_loft(cache, pic=OLD_PNG, hashed_from=PNG)  # the json belongs to PNG, the picture on disk is OLD_PNG
    s = start_maps(tmp_path, lambda: MAPS, lambda k: (CAMERA, PNG), cache_dir=cache)  # the live floor has boxes, no dock
    try:
        assert call(s, "GET", "/api/map?map=" + SAVED_KEY)[0] == 200
        saved = json.loads((cache / "floor-zone-m.json").read_text(encoding="utf-8"))
        assert "charger_position" not in saved["attrs"]  # the dock came from another picture: never reused
    finally:
        s.shutdown()
        s.server_close()


def test_a_saved_floor_pair_with_its_own_picture_keeps_its_dock(tmp_path):
    cache = tmp_path / "cache"
    _seed_loft(cache, pic=PNG, hashed_from=PNG)
    s = start_maps(tmp_path, lambda: MAPS, lambda k: (CAMERA, PNG), cache_dir=cache)
    try:
        assert call(s, "GET", "/api/map?map=" + SAVED_KEY)[0] == 200
        saved = json.loads((cache / "floor-zone-m.json").read_text(encoding="utf-8"))
        assert saved["attrs"]["charger_position"] == DOCK
    finally:
        s.shutdown()
        s.server_close()


def test_a_saved_floor_that_fails_reads_plain_and_names_the_floor(tmp_path):
    def boom(k):
        raise OSError("connection refused")
    s = start_maps(tmp_path, lambda: MAPS, boom)
    try:
        status, _, body = call(s, "GET", "/api/map?map=" + SAVED_KEY)
        m = json.loads(body)
        assert status == 200 and m["available"] is False
        assert m["message"] == "That floor's map is not available right now."
        assert "connection refused" not in body
        assert call(s, "GET", "/api/map.png?map=" + SAVED_KEY)[0] == 404
    finally:
        s.shutdown()
        s.server_close()


def test_posts_ignore_a_floor_key_and_never_touch_a_saved_floor(tmp_path):
    seen = []
    s = start_maps(tmp_path, lambda: MAPS, lambda k: seen.append(k) or (CAMERA, PNG))
    try:
        tok = csrf_of(s)
        status, _, out = call(s, "POST", "/api/preview?map=" + SAVED_KEY, DRAFT, {"X-CSRF": tok})
        assert status == 200 and json.loads(out)["ok"] is True
        status, _, _ = call(s, "POST", "/api/apply?map=" + SAVED_KEY, dict(DRAFT, confirm=True, plan_id="x" * 32),
                            {"X-CSRF": tok})
        assert status == 403 and s.RequestHandlerClass.transport.sent == []
        assert seen == []
    finally:
        s.shutdown()
        s.server_close()


def test_saved_floor_reads_are_cached_per_key_and_failures_are_not(tmp_path):
    calls = []
    flaky = [OSError("down")]

    def src(key):
        calls.append(key)
        if flaky:
            raise flaky.pop()
        return CAMERA, PNG
    get = ed.keyed_cached(src, ttl=60)
    with pytest.raises(OSError):
        get("a")  # the failure is raised and not cached
    get("a")  # so the retry reads again
    get("a")  # now cached for this key
    get("b")  # another key is its own read
    assert calls == ["a", "a", "b"]


def test_page_scripts_and_styles_all_carry_the_nonce_placeholder():
    ui = ed.UI_FILE.read_text("utf-8")
    tags = [m.group(0) for m in re.finditer(r"<(script|style)\b[^>]*>", ui)]
    assert len(tags) == 2 and all('nonce="{{NONCE}}"' in t for t in tags)


def test_page_has_the_floor_switcher_wording_and_asks_for_the_map_key():
    ui = ed.UI_FILE.read_text("utf-8")
    assert "read only." in ui and "floorswitch" in ui and "/api/map-switch" in ui and "window.confirm" in ui
    assert "That floor's map is not available right now." in ui
    assert "/api/maps" in ui and "encodeURIComponent(key)" in ui


def test_floor_buttons_size_to_their_text_so_the_active_marker_is_not_clipped():
    # the desktop capture showed "Active" cut off by the next button until the label stopped wrapping
    ui = ed.UI_FILE.read_text("utf-8")
    rule = re.search(r"\.floorbar \.seg button\{([^}]*)\}", ui)
    assert rule and "white-space:nowrap" in rule.group(1) and "flex:none" in rule.group(1)
    # the marker must not reuse .live, the 10px status dot, which crushed the word to 10px wide
    assert "class: 'floormark'" in ui and "class: 'live', text: 'Active'" not in ui


def test_numbered_saved_map_cameras_are_listed_and_the_live_floor_copy_is_dropped():
    """Real integration ids are camera.<device>_map_<n>, with the floor name in the friendly name."""
    states = [
        {"entity_id": "vacuum.dora_l40", "state": "docked", "attributes": {"selected_map": "GroundMap"}},
        {"entity_id": "camera.dora_l40_map", "state": "2026-12-06T20:19:15", "attributes": {"friendly_name": "Dora L40+ Current Map"}},
        {"entity_id": "camera.dora_l40_map_1", "state": "2026-12-06T20:18:59", "attributes": {"friendly_name": "Dora L40+ Saved Map Groundmap", "map_name": "GroundMap"}},
        {"entity_id": "camera.dora_l40_map_2", "state": "2026-12-06T16:47:48", "attributes": {"friendly_name": "Dora L40+ Saved Map Zone Mmap", "map_name": "Zone MMap"}},
    ]
    got = ed.map_entries(states, "vacuum.dora_l40")
    assert [m["key"] for m in got] == ["current", "camera.dora_l40_map_2"]
    assert got[1]["active"] is False


def test_offline_the_last_applied_floor_is_the_active_tab_with_no_current_copy(tmp_path):
    """Robot offline: the vacuum has no selected_map, so the saved state names the floor it last had applied."""
    offline_states = [
        {"entity_id": "vacuum.dora_l40", "state": "unavailable", "attributes": {}},
        {"entity_id": "camera.dora_l40_map_1", "state": "2026-12-06T20:18:59", "attributes": {"friendly_name": "Dora L40+ Saved Map Groundmap", "map_name": "GroundMap"}},
        {"entity_id": "camera.dora_l40_map_2", "state": "2026-12-06T16:47:48", "attributes": {"friendly_name": "Dora L40+ Saved Map Zone Mmap", "map_name": "Zone MMap"}},
    ]
    ed.save_state(tmp_path, {"state": "docked", "attributes": {"selected_map": "GroundMap"}})
    s = start_maps(tmp_path, lambda: ed.map_entries(offline_states, "vacuum.dora_l40"), lambda k: (CAMERA, PNG), cache_dir=tmp_path)
    try:
        status, _, body = call(s, "GET", "/api/maps")
        assert status == 200
        assert json.loads(body) == {"maps": [
            {"key": "current", "name": "GroundMap", "active": True},
            {"key": "camera.dora_l40_map_2", "name": "Zone MMap", "active": False, "map_id": None}]}
    finally:
        s.shutdown()
        s.server_close()


def test_no_selected_map_the_selected_saved_floor_names_the_live_tab_with_no_duplicate():
    """Integration reload: the vacuum briefly has no selected_map. The saved camera flagged selected IS the live floor."""
    states = [
        {"entity_id": "vacuum.dora_l40", "state": "docked", "attributes": {}},
        {"entity_id": "camera.dora_l40_map", "state": "x", "attributes": {"friendly_name": "Dora L40+ Current Map", "rooms": {"1": "Room A"}}},
        {"entity_id": "camera.dora_l40_map_1", "state": "x", "attributes": {"friendly_name": "Dora L40+ Saved Map Floorone", "map_name": "FloorOne", "selected": True, "rooms": {"1": "Room A"}}},
        {"entity_id": "camera.dora_l40_map_2", "state": "x", "attributes": {"friendly_name": "Dora L40+ Saved Map Floortwo", "map_name": "FloorTwo", "selected": False, "rooms": {"1": "Room 1"}}},
    ]
    want = [("current", "FloorOne"), ("camera.dora_l40_map_2", "FloorTwo")]
    assert [(m["key"], m["name"]) for m in ed.map_entries(states, "vacuum.dora_l40")] == want
    states[2]["attributes"]["selected"] = None  # no flag: the one saved floor with the live rooms is the live floor
    assert [(m["key"], m["name"]) for m in ed.map_entries(states, "vacuum.dora_l40")] == want


def test_last_applied_floor_changes_nothing_while_the_robot_reports_its_floor():
    maps = [{"key": "current", "name": "MapA", "active": True}, {"key": "camera.x_map_2", "name": "Zone M", "active": False}]
    assert ed.last_applied_floor(maps, None) == maps
    assert ed.last_applied_floor(maps, ({"attributes": {"selected_map": "Other"}}, "2026-12-06T10:00:00")) == maps


LOFT = {"id": "zone-m", "name": "Zone M", "every_days": 14, "days": ["Sat", "Tue", "Sun"],
            "pick": "lightest", "last_done": "2026-12-06", "steps": "Carry Dora up."}
TODAY = date(2026, 12, 6)


def test_reminders_view_cleans_a_valid_entry_and_computes_due_date():
    got = ed.reminders_view([LOFT], TODAY)
    assert got == [{"id": "zone-m", "name": "Zone M", "every_days": 14, "days": ["Sat", "Tue", "Sun"],
                    "pick": "lightest", "last_done": "2026-12-06", "steps": "Carry Dora up.", "last_guessed": False,
                    "due_date": "2026-12-20"}]


def test_reminders_due_date_crosses_month_and_year():
    entry = dict(LOFT, last_done="2026-12-25")
    assert ed.reminders_view([entry], TODAY)[0]["due_date"] == "2027-01-08"


def test_reminders_empty_or_bad_last_done_is_never_done_with_no_due_date():
    for value in ["", None, "2026-02-30", "6 Dec 2026", "2026-1-5", 20261206]:
        got = ed.reminders_view([dict(LOFT, last_done=value)], TODAY)
        assert got[0]["last_done"] is None and got[0]["due_date"] is None, value


def test_reminders_bad_entries_are_skipped_and_good_ones_kept():
    bad = [
        "Zone M",
        {"name": "", "every_days": 14, "days": ["Sat"]},
        {"name": "No cadence", "days": ["Sat"]},
        {"name": "Zero", "every_days": 0, "days": ["Sat"]},
        {"name": "Too long", "every_days": 366, "days": ["Sat"]},
        {"name": "Float", "every_days": 14.0, "days": ["Sat"]},
        {"name": "Bool", "every_days": True, "days": ["Sat"]},
        {"name": "No days", "every_days": 14, "days": []},
        {"name": "Only junk days", "every_days": 14, "days": ["Funday", 3]},
        {"name": "Days not a list", "every_days": 14, "days": "Sat"},
    ]
    got = ed.reminders_view(bad + [LOFT], TODAY)
    assert [r["name"] for r in got] == ["Zone M"]


def test_reminders_drop_unknown_days_and_default_unknown_pick_to_first():
    entry = dict(LOFT, days=["Sat", "Funday", "Sat", "Sun"], pick="random")
    got = ed.reminders_view([entry], TODAY)[0]
    assert got["days"] == ["Sat", "Sun"] and got["pick"] == "first"


def test_reminders_truncate_long_text_and_reject_a_non_list():
    got = ed.reminders_view([dict(LOFT, steps="x" * 500, name="  Zone M  ")], TODAY)[0]
    assert len(got["steps"]) == 300 and got["name"] == "Zone M"
    assert ed.reminders_view({"name": "Zone M"}, TODAY) == []
    assert ed.reminders_view(None, TODAY) == []


def test_page_has_no_hardcoded_loft_marker_or_mark_done_button():
    ui = ed.UI_FILE.read_text("utf-8")
    assert "Mark done" not in ui and "UP_KEY" not in ui and "loftDone" not in ui
    assert "writeZone M" not in ui and "loftState" not in ui and "UP_REMINDER" not in ui


def test_load_reminders_is_empty_when_file_key_or_json_is_missing_or_broken(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(ed, "REMINDERS_CONFIG", path)
    assert ed.load_reminders() == []  # no file
    path.write_text("{ not json", "utf-8")
    assert ed.load_reminders() == []  # broken JSON
    path.write_text(json.dumps({"ha_url": "x"}), "utf-8")
    assert ed.load_reminders() == []  # no reminders key
    path.write_text(json.dumps({"reminders": [LOFT]}), "utf-8")
    assert ed.load_reminders() == [LOFT]


def test_state_carries_reminders_read_fresh_and_never_the_token(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"ha_token": "SECRET-TOKEN-VALUE", "reminders": [LOFT]}), "utf-8")
    monkeypatch.setattr(ed, "REMINDERS_CONFIG", path)
    monkeypatch.setattr(ed.ds, "ha_get", lambda *a, **k: (_ for _ in ()).throw(OSError("no network in this test")))  # live path, no HA
    state = json.loads(FIXTURE.read_text("utf-8"))
    s = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=FakeTransport(False), snapshot_dir=tmp_path,
                       loader=lambda: state, log_dir=tmp_path, map_source=lambda: (CAMERA, PNG),
                       maps_source=lambda: [], saved_source=lambda k: (CAMERA, PNG))
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        status, _, body = call(s, "GET", "/api/state")
        assert status == 200 and "SECRET-TOKEN-VALUE" not in body and SETTINGS["token"] not in body
        d = json.loads(body)
        assert [r["id"] for r in d["reminders"]] == ["zone-m"]
        path.write_text(json.dumps({"reminders": []}), "utf-8")  # a hot edit shows on the next request
        assert json.loads(call(s, "GET", "/api/state")[2])["reminders"] == []
    finally:
        s.shutdown()
        s.server_close()


def _raw_post(port, path, csrf, length, body=b"", delay=0.3):
    """Headers first, the body `delay` seconds later, the way a slow client sends it. Returns every byte the server sent."""
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        s.sendall((f"POST {path} HTTP/1.1\r\nHost: localhost:{port}\r\nContent-Type: application/json\r\n"
                   f"Content-Length: {length}\r\nX-CSRF: {csrf}\r\n\r\n").encode("ascii"))
        time.sleep(delay)
        if body:
            s.sendall(body)
        data = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                return data
            data += chunk
    finally:
        s.close()


def _status(data):
    """The status code of the first reply line (the server answers HTTP/1.0, so the version is not compared)."""
    return int(data.split(b"\r\n", 1)[0].split()[1]) if data else None


def test_refused_post_reads_its_body_so_the_403_arrives(tmp_path):
    s = start(tmp_path, fixture=str(FIXTURE), transport=FakeTransport(False))
    try:
        for _ in range(3):  # the old code closed with the body unread: the client saw a reset, not the 403
            data = _raw_post(s.server_address[1], "/api/preview", "wrong-token", 200_000, body=b"x" * 200_000)
            assert _status(data) == 403 and b'"refused": "csrf"' in data
    finally:
        s.shutdown()
        s.server_close()


def test_oversize_post_reads_its_body_so_the_413_arrives(tmp_path):
    s = start(tmp_path, fixture=str(FIXTURE), transport=FakeTransport(False))
    try:
        tok = csrf_of(s)
        body = b"x" * (ed.MAX_BODY + 1000)
        for _ in range(3):
            data = _raw_post(s.server_address[1], "/api/preview", tok, len(body), body=body)
            assert _status(data) == 413
    finally:
        s.shutdown()
        s.server_close()


def test_bad_or_huge_content_length_still_gets_a_reply(tmp_path):
    s = start(tmp_path, fixture=str(FIXTURE), transport=FakeTransport(False))
    try:
        for length in ("abc", str(10 ** 12)):  # neither may hang the server: a reply comes within the drain timeout
            data = _raw_post(s.server_address[1], "/api/preview", "wrong-token", length, delay=0)
            assert _status(data) == 403, length
    finally:
        s.shutdown()
        s.server_close()


def test_map_switch_sends_the_floors_own_map_id_only_when_docked_and_logs_it(tmp_path):
    floors = [{"key": "current", "name": "Down", "active": True}, {"key": SAVED_KEY, "name": "Up", "active": False, "map_id": 13}]
    state = json.loads(FIXTURE.read_text("utf-8"))
    state["state"] = "docked"
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=FakeTransport(True), snapshot_dir=tmp_path,
                         loader=lambda: state, log_dir=tmp_path, map_source=lambda: (CAMERA, PNG),
                         maps_source=lambda: floors, saved_source=lambda k: (CAMERA, PNG))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    posted = []
    srv.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        tok = csrf_of(srv)
        status, _, _ = rcall(srv, "POST", "/api/map-switch", {"key": "current"}, {"X-CSRF": tok})
        assert status == 400 and posted == []
        status, _, _ = rcall(srv, "POST", "/api/map-switch", {"key": "camera.nope"}, {"X-CSRF": tok})
        assert status == 400 and posted == []
        status, _, out = rcall(srv, "POST", "/api/map-switch", {"key": SAVED_KEY}, {"X-CSRF": tok})
        assert status == 200 and json.loads(out)["floor"] == "Up"
        assert posted == [(ed.dw.SELECT_MAP_SERVICE, {"entity_id": "vacuum.dora_l40", "map_id": 13})]
        line = (tmp_path / "room-log.log").read_text("utf-8")
        assert "ok" in line and "field=floor" in line and "'map_id': 13" in line
        state["state"] = "cleaning"
        status, _, _ = rcall(srv, "POST", "/api/map-switch", {"key": SAVED_KEY}, {"X-CSRF": tok})
        assert status == 409 and len(posted) == 1
    finally:
        srv.shutdown()
        srv.server_close()


def test_editor_script_has_no_syntax_error(tmp_path):
    """A stray raw newline inside a JS string blanked the whole page once; parse the script with node."""
    import re, shutil, subprocess
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    ui = (Path(__file__).resolve().parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    js = max(re.findall(r"<script[^>]*>(.*?)</script>", ui, re.S), key=len)
    f = tmp_path / "ui.js"
    f.write_text(js, encoding="utf-8")
    r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert r.returncode == 0, r.stderr


def test_saved_rooms_is_the_one_place_that_reads_the_room_list():
    """Three write paths each swallowed a map-read failure silently; one helper now logs it."""
    src = (Path(__file__).resolve().parent.parent / "src" / "doradeck_edit.py").read_text(encoding="utf-8")
    assert src.count("self._saved_rooms()") >= 3  # order, suction/cycles save and mode paths all use it
    assert not re.search(r"except Exception:\s+(rooms|previous) = \{\}", src)  # no silent swallow left
    assert "room list unavailable" in src


def start_setting(tmp_path, monkeypatch, pair):
    import planner
    saved = {}
    monkeypatch.setattr(planner, "load_config", lambda *a, **k: {"room_settings": {"Zone A": pair} if pair else {}})
    monkeypatch.setattr(planner, "set_room_setting", lambda name, su, cy, **k: saved.update({name: (1 if su is None else su, 1 if cy is None else cy)}) or saved)
    return start_mode(tmp_path, monkeypatch, settings_pair=pair or (None, None)), saved


def test_room_edit_suction_sends_both_known_values_and_never_invents_the_other(tmp_path, monkeypatch):
    s, _ = start_setting(tmp_path, monkeypatch, (2, 3))
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        tok = csrf_of(s)
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "suction", "value": 3}, {"X-CSRF": tok})
        assert status == 200 and json.loads(out)["robot"] is True
        assert posted == [(ed.dw.ROOM_SERVICE, {"entity_id": "vacuum.dora_l40", "segment_id": [2], "suction_level": [3], "repeats": [3]})]
    finally:
        s.shutdown()
        s.server_close()
    s, _ = start_setting(tmp_path, monkeypatch, None)  # nothing saved for the room: the other value is unknown
    posted.clear()
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        tok = csrf_of(s)
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "cycles", "value": 2}, {"X-CSRF": tok})
        d = json.loads(out)
        assert status == 200 and d["robot"] is False and "other value" in d["warning"] and posted == []
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_suction_cycles_and_order_refuse_a_saved_floor(tmp_path, monkeypatch):
    s, _ = start_setting(tmp_path, monkeypatch, (2, 1))
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append(b))
    try:
        tok = csrf_of(s)
        for field in ("suction", "cycles", "order"):
            status, _, out = rcall(s, "POST", "/api/room-edit?map=" + SAVED_KEY, {"room": "Zone A", "field": field, "value": 1}, {"X-CSRF": tok})
            assert status == 409 and posted == [], field
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_refuses_a_room_not_on_the_map_for_every_field_before_any_write(tmp_path, monkeypatch):
    import planner
    weekly = []
    monkeypatch.setattr(planner, "set_weekly", lambda name, value, **k: weekly.append((name, value)) or {})
    s, saved = start_setting(tmp_path, monkeypatch, (2, 1))
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        tok = csrf_of(s)
        for field, value in (("suction", 3), ("cycles", 2), ("order", 1), ("weekly", 2), ("mode", 0)):
            status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone Z", "field": field, "value": value}, {"X-CSRF": tok})
            assert status == 400 and json.loads(out)["error"] == "That room is not on the robot map.", field
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone Z", "field": "suction", "value": 3, "preview": True}, {"X-CSRF": tok})
        assert status == 400, "a preview is refused too, before any confirm token is issued"
    finally:
        s.shutdown()
        s.server_close()
    assert saved == {} and weekly == [] and posted == []


def test_weekly_edit_from_a_saved_floor_is_not_refused_for_a_room_off_the_live_map(tmp_path, monkeypatch):
    import planner
    weekly = []
    monkeypatch.setattr(planner, "set_weekly", lambda name, value, **k: weekly.append((name, value)) or {name: value})
    s, _ = start_setting(tmp_path, monkeypatch, (2, 1))
    try:
        tok = csrf_of(s)
        status, _, out = rcall(s, "POST", "/api/room-edit?map=" + SAVED_KEY, {"room": "Saved Floor Room", "field": "weekly", "value": 2}, {"X-CSRF": tok})
        assert status == 200 and weekly == [("Saved Floor Room", 2)]
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_removal_of_a_stored_key_no_longer_on_the_map_still_works(tmp_path, monkeypatch):
    import planner
    s = start_mode(tmp_path, monkeypatch, settings_pair=(2, 1))
    saved = {}
    monkeypatch.setattr(planner, "load_config", lambda *a, **k: {"room_settings": {"Old Room": (2, 1)}})
    monkeypatch.setattr(planner, "set_room_setting", lambda name, su, cy, **k: saved.update({name: (su, cy)}) or saved)
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: None)
    try:
        tok = csrf_of(s)
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Old Room", "field": "suction", "value": None}, {"X-CSRF": tok})
        assert status == 200 and "Old Room" in saved
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_keeps_today_behaviour_when_the_map_cannot_be_read(tmp_path, monkeypatch):
    import planner
    s, saved = start_setting(tmp_path, monkeypatch, (2, 1))

    def unreadable():
        raise OSError("camera down")
    s.RequestHandlerClass.map_source = staticmethod(unreadable)
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: None)
    try:
        tok = csrf_of(s)
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone Z", "field": "cycles", "value": 2}, {"X-CSRF": tok})
        assert status == 200 and "Zone Z" in saved
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_fills_the_unknown_other_value_from_the_robot_itself(tmp_path, monkeypatch):
    s, _ = start_setting(tmp_path, monkeypatch, None)
    live = {"/api/states/select.dora_l40_room_2_suction_level": {"state": "turbo"},
            "/api/states/select.dora_l40_room_2_cleaning_times": {"state": "2x"}}
    monkeypatch.setattr(ed.ds, "ha_get", lambda path, settings: live[path])
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append(b))
    try:
        tok = csrf_of(s)
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "suction", "value": 1}, {"X-CSRF": tok})
        assert status == 200 and json.loads(out)["robot"] is True
        assert posted == [{"entity_id": "vacuum.dora_l40", "segment_id": [2], "suction_level": [1], "repeats": [2]}]
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_order_sends_exactly_one_sequence_and_refuses_bad_values_and_rooms(tmp_path, monkeypatch):
    s = start_mode(tmp_path, monkeypatch)
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        tok = csrf_of(s)
        for bad in ({"room": "Zone A", "field": "order", "value": 0}, {"room": "Zone A", "field": "order", "value": -2},
                    {"room": "No such room", "field": "order", "value": 1}, {"room": "Zone A", "field": "order", "value": "1"}):
            assert rcall(s, "POST", "/api/room-edit", bad, {"X-CSRF": tok})[0] == 400
        assert posted == []  # nothing reaches the robot on a refused change
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "order", "value": 1}, {"X-CSRF": tok})
        assert status == 200 and len(posted) == 1
        service, body = posted[0]
        assert service == ed.dw.SEQUENCE_SERVICE and body["entity_id"] == "vacuum.dora_l40"
        assert body["cleaning_sequence"][0] == 2 and len(set(body["cleaning_sequence"])) == len(body["cleaning_sequence"])
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_mode_never_invents_suction_or_cycles(tmp_path, monkeypatch):
    s, _ = start_setting(tmp_path, monkeypatch, None)  # no plan values for the room and no live read
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        tok = csrf_of(s)
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "mode", "value": 0}, {"X-CSRF": tok})
        assert status == 409 and "suction" in json.loads(out)["error"].lower()
        assert posted == []
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_mode_prefers_the_robots_live_values_over_the_plan(tmp_path, monkeypatch):
    s, _ = start_setting(tmp_path, monkeypatch, (2, 1))
    monkeypatch.setattr(ed.ec, "live_room_settings", lambda *a, **k: (3, 2))
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        tok = csrf_of(s)
        status, _, _ = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "mode", "value": 0}, {"X-CSRF": tok})
        assert status == 200
        assert posted[0][1]["suction_level"] == [3] and posted[0][1]["repeats"] == [2]
    finally:
        s.shutdown()
        s.server_close()


def test_reading_the_app_never_sends_anything_to_the_robot(tmp_path, monkeypatch):
    """Nothing is ever sent unprompted: every GET route, hit repeatedly (a page load and its polling), makes no robot call."""
    s = start_mode(tmp_path, monkeypatch)
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        for _ in range(3):
            for path in ("/", "/api/state", "/api/plan", "/api/map", "/api/maps", "/api/build", "/icon.png", "/favicon.ico"):
                call(s, "GET", path)
        assert posted == []
    finally:
        s.shutdown()
        s.server_close()


def test_reading_the_app_never_writes_the_schedule_even_with_writes_enabled(tmp_path):
    """Schedule transport twin of the room-write guard: writes on, every GET route hit, transport sent nothing."""
    t = FakeTransport(True)
    s = start(tmp_path, transport=t)
    try:
        for _ in range(3):
            for path in ("/", "/api/state", "/api/plan", "/api/map", "/api/maps", "/api/build"):
                call(s, "GET", path)
        assert t.sent == [] and t.state is None
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_robot_failure_keeps_the_local_save_warns_logs_and_frees_the_lock(tmp_path, monkeypatch):
    s, saved = start_setting(tmp_path, monkeypatch, (2, 3))

    def boom(path, body):
        raise ed.dw.WriteRefused("Dora said no")
    s.RequestHandlerClass.order_post = staticmethod(boom)
    try:
        tok = csrf_of(s)
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "suction", "value": 3}, {"X-CSRF": tok})
        res = json.loads(out)
        assert status == 200 and res["robot"] is False and "did not accept it" in res["warning"]
        assert saved["Zone A"] == (3, 3)  # the local plan keeps the change
        log = (tmp_path / "room-log.log").read_text("utf-8")
        assert "FAILED" in log and "Zone A" in log
        assert s.RequestHandlerClass.write_lock.acquire(blocking=False)  # the lock was released
        s.RequestHandlerClass.write_lock.release()
    finally:
        s.shutdown()
        s.server_close()


def test_map_switch_robot_failure_answers_409_logs_failed_and_frees_the_lock(tmp_path):
    floors = [{"key": "current", "name": "Down", "active": True}, {"key": SAVED_KEY, "name": "Up", "active": False, "map_id": 13}]
    state = json.loads(FIXTURE.read_text("utf-8"))
    state["state"] = "docked"
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=FakeTransport(True), snapshot_dir=tmp_path,
                         loader=lambda: state, log_dir=tmp_path, map_source=lambda: (CAMERA, PNG),
                         maps_source=lambda: floors, saved_source=lambda k: (CAMERA, PNG))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def boom(path, body):
        raise ed.dw.WriteRefused("Dora refused the floor change")
    srv.RequestHandlerClass.order_post = staticmethod(boom)
    try:
        tok = csrf_of(srv)
        status, _, out = rcall(srv, "POST", "/api/map-switch", {"key": SAVED_KEY}, {"X-CSRF": tok})
        assert status == 409 and json.loads(out)["ok"] is False
        assert "FAILED" in (tmp_path / "room-log.log").read_text("utf-8")
        assert srv.RequestHandlerClass.write_lock.acquire(blocking=False)
        srv.RequestHandlerClass.write_lock.release()
    finally:
        srv.shutdown()
        srv.server_close()


def test_apply_writes_exactly_the_existing_schedule_plus_the_previewed_task(tmp_path):
    """The exact value sent is the review's own output: the robot's current tasks plus the reviewed new one, nothing else."""
    t = FakeTransport(True)
    state = json.loads(FIXTURE.read_text("utf-8"))
    existing = [ed.dw._raw(x) for x in ed.ds.tasks_from_attribute(state["attributes"].get("schedule"))]
    t.live = ";".join(existing)  # the robot holds the same tasks as the fixture's attribute
    s = start(tmp_path, transport=t)
    try:
        tok = csrf_of(s)
        pv = json.loads(call(s, "POST", "/api/preview", DRAFT, {"X-CSRF": tok})[2])
        assert pv["ok"] and len(pv["new_tasks"]) == 1
        status, _, _ = call(s, "POST", "/api/apply", dict(DRAFT, confirm=True, plan_id=pv["plan_id"]), {"X-CSRF": tok})
        assert status == 200 and len(t.sent) == 1
        assert t.sent[0].split(";") == existing + [pv["new_tasks"][0]["string"]]
    finally:
        s.shutdown()
        s.server_close()


def test_apply_refuses_when_the_robot_read_fails_and_sends_nothing(tmp_path):
    """The robot read fails (live None), so the editor would fall back to the lossy Home Assistant attribute.
    A write built from that must be refused with a plain error, and nothing may reach the robot."""
    t = FakeTransport(True)
    s = start(tmp_path, transport=t)
    try:
        tok, pid = reviewed(s)
        status, _, out = call(s, "POST", "/api/apply", dict(DRAFT, confirm=True, plan_id=pid), {"X-CSRF": tok})
        assert status == 409
        assert "could not be read from the robot" in out and "nothing was sent" in out
        assert t.sent == []
        assert pid in s.RequestHandlerClass.plans  # the refusal did not spend the one-time plan id
        t.live = ROBOT4  # the robot read recovers; the old plan was reviewed against the lossy copy, so review again
        tok, pid2 = reviewed(s, tok=tok)
        status, _, out = call(s, "POST", "/api/apply", dict(DRAFT, confirm=True, plan_id=pid2), {"X-CSRF": tok})
        assert status == 200, out
        assert len(t.sent) == 1
    finally:
        s.shutdown()
        s.server_close()


ROBOT4 = ("5-0-13:00-1111111-1-1-0-0-1124208898;6-1-13:10-0100000-1-1-0-0-1124143370;"
          "7-2-13:20-0010000-1-1-0-0-1124143369;8-3-13:30-0001000-1-1-0-0-1124143369")


def test_apply_sends_untouched_robot_tasks_exactly_as_stored(tmp_path):
    """Through the editor's own preview and confirm: the robot's stored strings (states 0 to 3) go out verbatim."""
    t = FakeTransport(True)
    t.live = ROBOT4
    s = start(tmp_path, transport=t)
    try:
        tok = csrf_of(s)
        pv = json.loads(call(s, "POST", "/api/preview", DRAFT, {"X-CSRF": tok})[2])
        assert pv["ok"]
        status, _, _ = call(s, "POST", "/api/apply", dict(DRAFT, confirm=True, plan_id=pv["plan_id"]), {"X-CSRF": tok})
        assert status == 200
        assert t.sent == [ROBOT4 + ";" + pv["new_tasks"][0]["string"]]
    finally:
        s.shutdown()
        s.server_close()


def test_plan_id_changes_when_only_a_stored_task_state_changes(tmp_path, monkeypatch):
    """plan_id names the robot schedule it was reviewed against, so a state change on the robot needs a new review.
    One server (one CSRF salt) and no robot-read cache, so only the stored state differs between the two previews."""
    monkeypatch.setattr(ed, "READ_TTL", 0)
    t = FakeTransport(True)
    t.live = ROBOT4
    s = start(tmp_path, transport=t)
    try:
        tok = csrf_of(s)
        ids = []
        for live in (ROBOT4, ROBOT4.replace("7-2-", "7-1-")):
            t.live = live
            pv = json.loads(call(s, "POST", "/api/preview", DRAFT, {"X-CSRF": tok})[2])
            ids.append(pv["plan_id"])
    finally:
        s.shutdown()
        s.server_close()
    assert ids[0] != ids[1]


@pytest.mark.parametrize("path", ["/api/preview", "/api/apply", "/api/clear-order", "/api/room-edit", "/api/map-switch", "/__log"])
def test_every_post_route_refuses_without_csrf_or_from_a_foreign_origin_and_sends_nothing(tmp_path, path):
    """BL-155: one gate covers every POST route, so no route can be added that skips it."""
    ft = FakeTransport(False)
    s = start(tmp_path, fixture=str(FIXTURE), transport=ft)
    try:
        body = {"confirm": True, "plan_id": "x", "room": 2, "order": 1, "map_id": 1}
        tok = csrf_of(s)
        assert call(s, "POST", path, body)[0] == 403
        assert call(s, "POST", path, body, {"X-CSRF": "wrong"})[0] == 403
        assert call(s, "POST", path, body, {"X-CSRF": tok, "Origin": "http://evil.example"})[0] == 403
        assert call(s, "POST", path, body, {"X-CSRF": tok}, host="evil.example")[0] == 403
        assert ft.sent == []
    finally:
        s.shutdown()
        s.server_close()


def test_every_robot_bound_room_or_floor_call_goes_through_the_confirm_dialog():
    """BL-136 + UI-2: each robot-bound call (table, setup panel, floor switch) previews, shows the server's summary, then sends the plan_id."""
    ui = (Path(ed.__file__).parent / "editor_ui.html").read_text(encoding="utf-8")
    assert "function confirmEdits(" in ui and "preview: true" in ui and "plan_id: rs[k].json.plan_id" in ui
    assert ui.index("askConfirm(title, said") < ui.index("plan_id: rs[k].json.plan_id")  # the dialog names the change before any plan_id is handed on
    for call_site in ("api('/api/room-edit', {room: r.name, field: field, value: v})", "api('/api/room-edit', {room: r.name, field: 'mode'",
                      "api('/api/map-switch', {key: floor.key})"):
        assert call_site not in ui.replace("sent || {room: r.name, field: field, value: v}", "")  # no unconfirmed robot call is left
    for needed in ("confirmEdits('/api/room-edit', [{room: r.name, field: field, value: v0}]", "confirmEdits('/api/room-edit', [{room: r.name, field: 'mode', value: 0}]",
                   "confirmEdits('/api/map-switch', [{key: floor.key}]", "confirmEdits('/api/room-edit', todo.map(", "confirmEdits('/api/room-edit', picked.map("):
        assert needed in ui, needed


def test_live_table_reads_each_rooms_own_values_with_one_get_only(monkeypatch):
    """BL-154 / UI-4: the Map table's values come from the robot's per-room entities in ONE /api/states read; unreadable rooms are left out."""
    seen = []
    states = [{"entity_id": "select.dora_l40_room_2_suction_level", "state": "turbo"},
              {"entity_id": "select.dora_l40_room_2_cleaning_times", "state": "2x"},
              {"entity_id": "select.dora_l40_room_3_suction_level", "state": "unavailable"}]
    monkeypatch.setattr(ed.ds, "ha_get", lambda path, settings: seen.append(path) or states)
    h = types.SimpleNamespace(settings={"entity": "vacuum.dora_l40"})
    cam = {"rooms": {"2": {"name": "Zone A", "room_id": 2}, "3": {"name": "Zone L", "room_id": 3}}}
    assert ed.EditHandler._live_table(h, cam) == {"Zone A": (3, 2)}
    assert seen == ["/api/states"]


def test_rooms_table_has_a_confirmed_set_all_for_per_week_only():
    """BL-157 slice: one confirm, then each room saves through the normal Per week path (local only, never the robot)."""
    html = (Path(__file__).resolve().parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    block = html.split("function bulkWeekly(v)", 1)[1].split("var COLMENU", 1)[0]
    assert "askConfirm(" in block and "DoraDeck only" in block and "every room" in block and "c.r.daily" not in block
    assert "'/api/room-edit'" not in block and "suction" not in block.lower()


def test_room_edit_rejects_malformed_requests_before_touching_anything(tmp_path, monkeypatch):
    s = start_mode(tmp_path, monkeypatch)
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append(b))
    try:
        tok = csrf_of(s)
        bad = [{"room": "", "field": "suction", "value": 1}, {"room": 5, "field": "suction", "value": 1},
               {"room": "K" * 61, "field": "suction", "value": 1}, {"room": "Zone A", "field": "colour", "value": 1},
               {"room": "Zone A", "field": "suction", "value": True}, {"room": "Zone A", "field": "suction", "value": "2"},
               {"room": "Zone A", "field": "suction", "value": 1.5}]
        for body in bad:
            status, _, out = rcall(s, "POST", "/api/room-edit", body, {"X-CSRF": tok})
            assert status == 400 and json.loads(out)["ok"] is False, body
        assert posted == []
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_save_failures_answer_plainly_without_leaking_detail(tmp_path, monkeypatch):
    s = start_mode(tmp_path, monkeypatch)
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append(b))
    try:
        tok = csrf_of(s)

        def disk_full(*a, **k):
            raise OSError("C:/secret/path disk full")

        monkeypatch.setattr(ed.planner, "set_weekly", disk_full)
        monkeypatch.setattr(ed.planner, "set_room_setting", disk_full)
        for field in ("weekly", "suction"):
            status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": field, "value": 1}, {"X-CSRF": tok})
            assert status == 500 and "See the log" in json.loads(out)["error"] and "secret" not in out, field
        assert posted == []  # a failed local save never reaches the robot

        def refused(*a, **k):
            raise ed.planner.PlannerError("not allowed")

        monkeypatch.setattr(ed.planner, "set_weekly", refused)
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "weekly", "value": 9}, {"X-CSRF": tok})
        assert status == 400 and json.loads(out)["error"] == "not allowed"
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_weekly_accepts_daily_seven_and_refuses_three(tmp_path, monkeypatch):
    import shutil
    import planner
    path = tmp_path / "planner.json"
    shutil.copy(planner.EXAMPLE_FILE, path)
    monkeypatch.setattr(planner, "PLANNER_FILE", path)
    s = start_mode(tmp_path, monkeypatch)
    try:
        tok = csrf_of(s)
        status, _, out = call(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "weekly", "value": 7}, {"X-CSRF": tok})
        assert status == 200 and json.loads(out)["ok"] is True and json.loads(out)["weekly"] == 7
        assert json.loads(path.read_text("utf-8"))["cleans_per_week"]["Zone A"] == 7
        status, _, out = call(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "weekly", "value": 3}, {"X-CSRF": tok})
        assert status == 400
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_mode_failure_branches_answer_plainly(tmp_path, monkeypatch):
    s = start_mode(tmp_path, monkeypatch)
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append(b))
    body = {"room": "Zone A", "field": "mode", "value": 0}
    try:
        tok = csrf_of(s)
        status, _, out = rcall(s, "POST", "/api/room-edit", dict(body, room="Nowhere"), {"X-CSRF": tok})
        assert status == 400 and "not on the robot map" in json.loads(out)["error"] and posted == []
        lock = s.RequestHandlerClass.write_lock
        lock.acquire()
        try:
            status, _, out = rcall(s, "POST", "/api/room-edit", body, {"X-CSRF": tok})
            assert status == 409 and "Another write" in json.loads(out)["error"] and posted == []
        finally:
            lock.release()

        def refused(*a, **k):
            raise ed.dw.WriteRefused("Home Assistant said no")

        monkeypatch.setattr(ed.dw, "set_room_cleaning", refused)
        status, _, out = rcall(s, "POST", "/api/room-edit", body, {"X-CSRF": tok})
        assert status == 409 and json.loads(out)["error"] == "Home Assistant said no"

        def boom(*a, **k):
            raise RuntimeError("C:/secret/trace")

        monkeypatch.setattr(ed.dw, "set_room_cleaning", boom)
        status, _, out = rcall(s, "POST", "/api/room-edit", body, {"X-CSRF": tok})
        assert status == 500 and "See the log" in json.loads(out)["error"] and "secret" not in out
        # The 500 reaches the client before the server thread leaves its finally, so wait a bounded moment, then assert.
        deadline = time.monotonic() + 5
        while lock.locked() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not lock.locked()  # a failed write never leaves the lock held
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_suction_saved_locally_when_the_robot_refuses(tmp_path, monkeypatch):
    s = start_mode(tmp_path, monkeypatch)
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: None)
    saved = []
    monkeypatch.setattr(ed.planner, "set_room_setting", lambda n, su, cy, backup_dir=None, **k: saved.append((n, su, cy)) or {n: (su, cy)})

    def refused(*a, **k):
        raise ed.dw.WriteRefused("no")

    monkeypatch.setattr(ed.dw, "set_room_cleaning", refused)
    try:
        status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "suction", "value": 3}, {"X-CSRF": csrf_of(s)})
        d = json.loads(out)
        assert saved == [("Zone A", 3, 1)] and d["ok"] is True and d["robot"] is False
    finally:
        s.shutdown()
        s.server_close()


def test_page_never_uses_a_native_browser_dialog():
    """Webapp standard: confirms are in-page modals with a Cancel button, never alert, confirm or prompt."""
    import re
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert not re.search(r"\b(?:window\.)?(?:alert|confirm|prompt)\s*\(", html.replace("askConfirm(", "ask("))
    assert "function askConfirm(" in html and "'Cancel'" in html


def test_page_styles_its_scrollbars_instead_of_using_the_browser_default():
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")
    assert "scrollbar-color:" in html and "::-webkit-scrollbar-thumb" in html


def test_room_edit_sends_the_pair_merged_under_the_planner_lock(tmp_path, monkeypatch):
    """Two edits whose pre-read of the pair is stale (the other edit landed in between) still end with both values stored and sent."""
    import shutil
    import planner
    path = tmp_path / "planner.json"
    shutil.copy(planner.EXAMPLE_FILE, path)
    planner.set_room_setting("Zone A", 1, 1, path=path)
    monkeypatch.setattr(planner, "PLANNER_FILE", path)
    stale = {"room_settings": {"Zone A": (1, 1)}}
    s = start_mode(tmp_path, monkeypatch)
    monkeypatch.setattr(planner, "load_config", lambda *a, **k: stale)  # every handler pre-read sees the old pair
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        tok = csrf_of(s)
        for field, value in (("suction", 3), ("cycles", 2)):
            status, _, out = rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": field, "value": value}, {"X-CSRF": tok})
            assert status == 200 and json.loads(out)["robot"] is True
        assert posted[-1][1]["suction_level"] == [3] and posted[-1][1]["repeats"] == [2]
        stored = json.loads(path.read_text("utf-8"))["room_settings"]["Zone A"]
        assert stored == [3, 2]
        assert json.loads(out)["suction"] == 3 and json.loads(out)["cycles"] == 2
    finally:
        s.shutdown()
        s.server_close()


def test_preview_and_apply_use_the_robots_own_list_when_ha_lags(tmp_path):
    """The HA attribute lags the robot: preview and apply both build from transport.read() and agree on one plan_id."""
    t = FakeTransport(True)
    t.live = "7-1-06:00-1111111-1-1-0-0-0"  # the robot has one task the fixture's HA list does not
    s = start(tmp_path, transport=t)
    try:
        tok = csrf_of(s)
        pv = json.loads(call(s, "POST", "/api/preview", DRAFT, {"X-CSRF": tok})[2])
        assert pv["ok"] and pv["source"] == "robot"
        status, _, out = call(s, "POST", "/api/apply", dict(DRAFT, confirm=True, plan_id=pv["plan_id"]), {"X-CSRF": tok})
        assert status == 200
        assert t.sent[0].startswith("7-1-06:00-1111111-1-1-0-0-0;")  # the robot's list, not HA's, is the base
    finally:
        s.shutdown()
        s.server_close()


def test_preview_falls_back_to_ha_and_says_so_when_read_fails(tmp_path):
    t = FakeTransport(True)  # no live value and nothing sent: read raises
    s = start(tmp_path, transport=t)
    try:
        tok = csrf_of(s)
        pv = json.loads(call(s, "POST", "/api/preview", DRAFT, {"X-CSRF": tok})[2])
        assert pv["ok"] and pv["source"] == "ha"
        status, _, out = call(s, "POST", "/api/apply", dict(DRAFT, confirm=True, plan_id=pv["plan_id"]), {"X-CSRF": tok})
        assert status == 409 and "could not be read from the robot" in out  # the fallback never sends
        assert t.sent == []
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_sends_the_robots_live_partner_value_not_the_plan_files(tmp_path, monkeypatch):
    """A single-field change keeps the OTHER field as Dora holds it now, even when the plan file says something else."""
    s, saved = start_setting(tmp_path, monkeypatch, (2, 3))  # the plan file says suction 2, cycles 3
    monkeypatch.setattr(ed.ec, "live_room_settings", lambda *a, **k: (0, 1))  # Dora herself holds suction 0, cycles 1
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        tok = csrf_of(s)
        assert rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "suction", "value": 3}, {"X-CSRF": tok})[0] == 200
        assert posted[-1][1]["suction_level"] == [3] and posted[-1][1]["repeats"] == [1]  # cycles from the robot, not the file's 3
        assert rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "cycles", "value": 2}, {"X-CSRF": tok})[0] == 200
        assert posted[-1][1]["suction_level"] == [0] and posted[-1][1]["repeats"] == [2]  # suction from the robot, not the file's 2
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_falls_back_to_the_plan_partner_only_when_the_robot_cannot_be_read(tmp_path, monkeypatch):
    s, _ = start_setting(tmp_path, monkeypatch, (2, 3))
    monkeypatch.setattr(ed.ec, "live_room_settings", lambda *a, **k: (None, None))
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        assert rcall(s, "POST", "/api/room-edit", {"room": "Zone A", "field": "suction", "value": 1}, {"X-CSRF": csrf_of(s)})[0] == 200
        assert posted[-1][1]["suction_level"] == [1] and posted[-1][1]["repeats"] == [3]
    finally:
        s.shutdown()
        s.server_close()


def test_room_edit_to_the_robot_is_refused_without_a_valid_confirm_token(tmp_path, monkeypatch):
    """UI-2: the apply call needs the plan_id a preview issued for exactly these inputs; nothing reaches the robot or the plan file otherwise."""
    s, saved = start_setting(tmp_path, monkeypatch, (2, 3))
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        tok = csrf_of(s)
        hdr = {"X-CSRF": tok}
        body = {"room": "Zone A", "field": "suction", "value": 3}
        for field, value in (("suction", 3), ("cycles", 2), ("order", 1), ("mode", 0)):
            b = {"room": "Zone A", "field": field, "value": value}
            assert call(s, "POST", "/api/room-edit", b, hdr)[0] == 400
            assert call(s, "POST", "/api/room-edit", dict(b, plan_id="nope"), hdr)[0] == 400
            assert call(s, "POST", "/api/room-edit", dict(b, plan_id=123, confirm=True), hdr)[0] == 400
        assert posted == [] and saved == {}
        status, _, out = call(s, "POST", "/api/room-edit", dict(body, preview=True), hdr)
        pv = json.loads(out)
        assert status == 200 and pv["preview"] is True and "Zone A" in pv["summary"] and "Max" in pv["summary"]
        assert posted == [] and saved == {}  # a preview writes nothing, locally or to the robot
        other = dict(body, value=2, plan_id=pv["plan_id"])  # a token for different inputs is refused
        assert call(s, "POST", "/api/room-edit", other, hdr)[0] == 400
        assert call(s, "POST", "/api/room-edit?map=" + SAVED_KEY, dict(body, plan_id=pv["plan_id"]), hdr)[0] == 400
        assert posted == [] and saved == {}
        status, _, out = call(s, "POST", "/api/room-edit", dict(body, plan_id=pv["plan_id"]), hdr)
        assert status == 200 and json.loads(out)["robot"] is True and len(posted) == 1
        assert call(s, "POST", "/api/room-edit", dict(body, plan_id=pv["plan_id"]), hdr)[0] == 400  # single use
        assert len(posted) == 1
    finally:
        s.shutdown()
        s.server_close()


def test_map_switch_is_refused_without_a_valid_confirm_token(tmp_path):
    floors = [{"key": "current", "name": "Down", "active": True}, {"key": SAVED_KEY, "name": "Up", "active": False, "map_id": 13}]
    state = json.loads(FIXTURE.read_text("utf-8"))
    state["state"] = "docked"
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=FakeTransport(True), snapshot_dir=tmp_path,
                         loader=lambda: state, log_dir=tmp_path, map_source=lambda: (CAMERA, PNG),
                         maps_source=lambda: floors, saved_source=lambda k: (CAMERA, PNG))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    posted = []
    srv.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        hdr = {"X-CSRF": csrf_of(srv)}
        assert call(srv, "POST", "/api/map-switch", {"key": SAVED_KEY}, hdr)[0] == 400
        assert call(srv, "POST", "/api/map-switch", {"key": SAVED_KEY, "plan_id": "x"}, hdr)[0] == 400
        assert call(srv, "POST", "/api/map-switch", {"key": SAVED_KEY, "confirm": True}, hdr)[0] == 400
        assert posted == []
        status, _, out = call(srv, "POST", "/api/map-switch", {"key": SAVED_KEY, "preview": True}, hdr)
        pv = json.loads(out)
        assert status == 200 and "Up" in pv["summary"] and posted == []
        assert call(srv, "POST", "/api/map-switch", {"key": "camera.nope", "plan_id": pv["plan_id"]}, hdr)[0] == 400
        assert posted == []
        status, _, out = call(srv, "POST", "/api/map-switch", {"key": SAVED_KEY, "plan_id": pv["plan_id"]}, hdr)
        assert status == 200 and len(posted) == 1
        assert call(srv, "POST", "/api/map-switch", {"key": SAVED_KEY, "plan_id": pv["plan_id"]}, hdr)[0] == 400
        assert len(posted) == 1
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_confirm_token_is_not_valid_for_another_csrf_session(tmp_path, monkeypatch):
    s, _ = start_setting(tmp_path, monkeypatch, (2, 3))
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append((p, b)))
    try:
        hdr = {"X-CSRF": csrf_of(s)}
        body = {"room": "Zone A", "field": "suction", "value": 3}
        pid = json.loads(call(s, "POST", "/api/room-edit", dict(body, preview=True), hdr)[2])["plan_id"]
        s.RequestHandlerClass.csrf = "a-different-page-token"  # a restarted page holds a new token: the old plan_id no longer matches
        assert call(s, "POST", "/api/room-edit", dict(body, plan_id=pid), {"X-CSRF": "a-different-page-token"})[0] == 400
        assert posted == []
    finally:
        s.shutdown()
        s.server_close()


def test_floor_label_matches_the_page_display_name():
    assert ed.floor_label("firstmap") == "FirstMap" and ed.floor_label("groundmap") == "GroundMap" and ed.floor_label("up") == "Up"


def test_preview_passes_reasons_through_to_every_row(srv):
    tok = csrf_of(srv)
    body = {"adds": [{"days": ["Mon"], "time": "13:00", "rooms": [2, 11], "reason": "plan adds it"}],
            "edits": [], "deletes": [], "reasons": {"deletes": {}}}
    d = json.loads(call(srv, "POST", "/api/preview", body, {"X-CSRF": tok})[2])
    assert d["ok"] and d["new_tasks"][0]["reason"] == "plan adds it"
    d = json.loads(call(srv, "POST", "/api/preview", {"adds": [], "edits": [], "deletes": [], "reasons": "junk"}, {"X-CSRF": tok})[2])
    assert "ok" in d


def test_order_by_frequency_is_gated_then_sends_every_visible_room_once_and_the_id_is_spent(tmp_path):
    s = start(tmp_path, transport=FakeTransport(False))
    try:
        tok = csrf_of(s)
        assert call(s, "POST", "/api/order-by-frequency", {"preview": True})[0] == 403                      # no csrf
        assert call(s, "POST", "/api/order-by-frequency", {"preview": True}, {"X-CSRF": tok})[0] == 403     # writes off
    finally:
        s.shutdown()
        s.server_close()
    s = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=FakeTransport(True), snapshot_dir=tmp_path,
                       loader=lambda: json.loads(FIXTURE.read_text("utf-8")), log_dir=tmp_path,
                       map_source=lambda: (CAMERA, PNG))
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append(b))
    try:
        tok = csrf_of(s)
        assert call(s, "POST", "/api/order-by-frequency", {}, {"X-CSRF": tok})[0] == 400                    # no plan
        pv = json.loads(call(s, "POST", "/api/order-by-frequency", {"preview": True}, {"X-CSRF": tok})[2])
        assert pv["plan_id"] and posted == []
        assert call(s, "POST", "/api/order-by-frequency", {"plan_id": pv["plan_id"]}, {"X-CSRF": tok})[0] == 200
        assert sorted(posted[0]["cleaning_sequence"]) == sorted(int(k) for k, r in CAMERA["rooms"].items() if r.get("visibility") != "Hidden")
        assert call(s, "POST", "/api/order-by-frequency", {"plan_id": pv["plan_id"]}, {"X-CSRF": tok})[0] == 400  # single use
        assert len(posted) == 1
    finally:
        s.shutdown()
        s.server_close()


def test_page_never_rereads_the_map_sooner_than_home_assistant_catches_up():
    import re
    html = (Path(__file__).resolve().parent.parent / "src" / "editor_ui.html").read_text("utf-8")
    delays = [int(m) for m in re.findall(r"setTimeout\(loadMap,\s*(\d+)\)", html)]
    assert all(d == 0 or d >= 9000 or d == 1000 for d in delays), delays   # 1000 is the busy-table retry; 0 a state flip
    assert "applyOrder" in html and "/api/order-by-frequency" in html


def _run(start, kind="Whole home", area=53.0, minutes=121.0):
    return {"start": start, "kind": kind, "area_m2": area, "minutes": minutes}


OPTED = dict(LOFT, from_runs="whole_home")


def test_reminder_last_done_follows_a_matching_whole_home_run_on_a_reminder_day():
    got = ed.reminders_view([OPTED], TODAY, [_run("2026-12-15 16:24")])[0]  # Tue 15 Dec, whole home, 53 m2, 121 min
    assert got["last_done"] == "2026-12-15" and got["last_guessed"] is True and got["due_date"] == "2026-12-29"


def test_reminder_ignores_runs_that_do_not_look_like_the_chore():
    runs = [_run("2026-12-16 16:24"),                      # Wed: not a reminder day
            _run("2026-12-15 13:00", kind="Selected rooms"),  # not whole home
            _run("2026-12-15 16:24", area=0.0, minutes=0.0),  # a failed start that cleaned nothing
            _run("2026-12-15 16:24", area=12.0, minutes=20.0)]  # too small to be the whole other floor
    got = ed.reminders_view([OPTED], TODAY, runs)[0]
    assert got["last_done"] == "2026-12-06" and got["last_guessed"] is False


def test_reminder_without_the_opt_in_or_with_a_newer_hand_date_is_untouched():
    assert ed.reminders_view([LOFT], TODAY, [_run("2026-12-15 16:24")])[0]["last_guessed"] is False
    newer = dict(OPTED, last_done="2026-12-20")
    got = ed.reminders_view([newer], TODAY, [_run("2026-12-15 16:24")])[0]
    assert got["last_done"] == "2026-12-20" and got["last_guessed"] is False


def test_phone_home_screen_icons_and_manifest(srv):
    import json as _json
    import app_icon
    html =call(srv, "GET", "/")[2]
    assert 'rel="apple-touch-icon" href="/icon-180.png"' in html and 'rel="manifest"' in html
    for size in (180, 192, 512):
        status, headers, _ = call(srv, "GET", f"/icon-{size}.png")
        assert status == 200 and headers["Content-Type"] == "image/png"
        from PIL import Image
        img = Image.open(app_icon.ICONS_DIR / f"touch-{size}.png")
        assert img.size == (size, size) and img.mode == "RGB"
    status, headers, body = call(srv, "GET", "/manifest.webmanifest")
    m = _json.loads(body)
    assert status == 200 and m["display"] == "standalone" and {i["sizes"] for i in m["icons"]} == {"192x192", "512x512"}
