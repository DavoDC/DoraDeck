"""Regression tests for three hunt findings: clear-order on a failed map read, plan eviction under a batch,
and a boolean in the deletes list being read as task id 1. Fixtures are the ones in test_doradeck_edit.py."""
import json
import threading

import doradeck_edit as ed
from test_doradeck_edit import DRAFT, FIXTURE, ROBOT4, SETTINGS, FakeTransport, call, csrf_of, start


def start_with_map(tmp_path, map_source, transport):
    srv = ed.make_server("127.0.0.1", 0, SETTINGS, None, transport=transport, snapshot_dir=tmp_path,
                         loader=lambda: json.loads(FIXTURE.read_text("utf-8")), log_dir=tmp_path, map_source=map_source)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


def broken_map():
    raise RuntimeError("camera map unreachable")


def test_clear_order_stops_with_409_when_the_map_read_fails(tmp_path):
    t = FakeTransport(True)
    s = start_with_map(tmp_path, broken_map, t)
    posted = []
    s.RequestHandlerClass.order_post = staticmethod(lambda p, b: posted.append(b))
    try:
        tok = csrf_of(s)
        pv_status, _, pv_out = call(s, "POST", "/api/clear-order", {"preview": True}, {"X-CSRF": tok})
        assert pv_status == 200, pv_out
        pid = json.loads(pv_out)["plan_id"]
        status, _, out = call(s, "POST", "/api/clear-order", {"plan_id": pid}, {"X-CSRF": tok})
        assert status == 409, out
        assert posted == [] and t.sent == []
        assert list(tmp_path.glob("snapshot-*.txt")) == []
    finally:
        s.shutdown()
        s.server_close()


def test_twenty_five_previews_keep_the_first_plan_applicable(tmp_path):
    t = FakeTransport(True)
    t.live = ROBOT4  # the robot read works: the first plan's apply really sends
    s = start(tmp_path, transport=t)
    try:
        tok = csrf_of(s)
        plans = []
        for i in range(25):  # the set-all batch fires one preview per room before any send
            draft = {"adds": [{"days": ["Mon"], "time": f"{6 + i // 12:02d}:{(i % 12) * 5:02d}", "rooms": [2]}],
                     "edits": [], "deletes": []}
            pv = json.loads(call(s, "POST", "/api/preview", draft, {"X-CSRF": tok})[2])
            assert pv["ok"] is True, pv
            plans.append((draft, pv["plan_id"]))
        draft, pid = plans[0]
        status, _, out = call(s, "POST", "/api/apply", dict(draft, confirm=True, plan_id=pid), {"X-CSRF": tok})
        assert status == 200, out
        assert len(t.sent) == 1
    finally:
        s.shutdown()
        s.server_close()


def test_a_boolean_delete_is_ignored_like_any_non_int(tmp_path):
    s = start(tmp_path, transport=FakeTransport(True))
    try:
        tok = csrf_of(s)

        def preview(deletes):
            return call(s, "POST", "/api/preview", {"adds": [], "edits": [], "deletes": deletes}, {"X-CSRF": tok})

        as_bool = preview([True])
        as_text = preview(["x"])  # a non-int entry is dropped by _draft: the baseline for "ignored"
        assert as_bool[0] == as_text[0] and as_bool[2] == as_text[2], as_bool[2]
    finally:
        s.shutdown()
        s.server_close()
