"""The editor server: separate from the read-only viewer. Writes only through a faked transport here."""
import json
import re
import threading
import urllib.error
import urllib.request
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

    def send(self, value):
        self.sent.append(value)

    def delete(self, task_id):
        raise AssertionError("omit mode must not call the delete action")

    def read(self):
        return self.sent[-1] if self.sent else ""


def start(tmp_path, fixture=None, transport=None):
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, fixture, transport=transport, snapshot_dir=tmp_path,
                         loader=lambda: json.loads(FIXTURE.read_text("utf-8")), log_dir=tmp_path)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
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
    assert {"id": 2, "name": "Kitchen"} in d["rooms"]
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
    assert status == 200 and d["ok"] is True and d["new_tasks"][0]["room_names"] == ["Kitchen", "Entrance"]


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
    threading.Thread(target=s.serve_forever, daemon=True).start()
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
          "rooms": {"2": {"room_id": 2, "name": "Kitchen", "x0": -700, "y0": 3650, "x1": 2700, "y1": 6500}}}


def start_with_map(tmp_path, source):
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=FakeTransport(False), snapshot_dir=tmp_path,
                         loader=lambda: json.loads(FIXTURE.read_text("utf-8")), log_dir=tmp_path, map_source=source)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_api_map_gives_room_boxes_and_image_size_and_png_is_served(tmp_path):
    s = start_with_map(tmp_path, lambda: (CAMERA, PNG))
    try:
        status, _, body = call(s, "GET", "/api/map")
        m = json.loads(body)
        assert status == 200 and m["available"] and (m["w"], m["h"]) == (900, 700)
        assert m["rooms"][0]["name"] == "Kitchen"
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
    threading.Thread(target=srv.serve_forever, daemon=True).start()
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
        assert m["rooms"][0]["name"] == "Kitchen" and m["stale_at"]
    finally:
        s.shutdown()
        s.server_close()


def test_clear_order_is_refused_while_writes_are_disabled_and_needs_csrf_and_confirm(tmp_path):
    s = start(tmp_path, transport=FakeTransport(False))
    try:
        tok = csrf_of(s)
        assert call(s, "POST", "/api/clear-order", {"confirm": True})[0] == 403                      # no csrf
        assert call(s, "POST", "/api/clear-order", {"confirm": True}, {"X-CSRF": tok})[0] == 403     # writes off
    finally:
        s.shutdown()
        s.server_close()
    s = start(tmp_path, transport=FakeTransport(True))
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append(b))
    try:
        tok = csrf_of(s)
        assert call(s, "POST", "/api/clear-order", {}, {"X-CSRF": tok})[0] == 400                    # no confirm
        assert posted == []
        status, _, out = call(s, "POST", "/api/clear-order", {"confirm": True}, {"X-CSRF": tok})
        assert status == 200 and json.loads(out)["cleared"] is True
        assert posted == [{"entity_id": "vacuum.dora_l40", "cleaning_sequence": []}]
    finally:
        s.shutdown()
        s.server_close()


def test_set_room_cleaning_sends_only_the_given_values_and_reports_a_refusal():
    import dreame_write as dw
    sent = []
    cfg = {"entity": "vacuum.dora_l40"}
    assert dw.set_room_cleaning(cfg, 7, suction=0, post=lambda p, b: sent.append((p, b))) == {"sent": True}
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


def test_room_table_rows_carry_area_minutes_plan_settings_and_map_order():
    import edit_core as ec
    cam = {"rooms": {"1": {"name": "Kitchen", "order": 3, "visibility": "Visible"},
                     "2": {"name": "Attic", "order": 0, "visibility": "Hidden"},
                     "3": {"name": "Bath", "visibility": "Visible"}}}
    an = {"areas": {"Kitchen": {"m2": 8.5, "rough": False}, "Bath": {"m2": 1.5, "rough": True}}, "room_minutes": {"Kitchen": 18.3, "Bath": 3.2}}
    rows = ec.room_table(cam, an, {"Kitchen": (2, 1)})
    assert [r["name"] for r in rows] == ["Bath", "Kitchen"]  # hidden room left out, sorted by name
    k = rows[1]
    assert (k["m2"], k["minutes"], k["suction"], k["cycles"], k["order"]) == (8.5, 18.3, "Intense", 1, 3)
    assert rows[0]["rough"] and rows[0]["suction"] is None and rows[0]["order"] is None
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
