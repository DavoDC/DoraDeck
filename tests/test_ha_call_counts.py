"""Home Assistant GET counts: an offline /api/map, repeat /api/map inside the TTL, and one payload build per /api/apply."""
import json
import threading

import doradeck_edit as ed
import test_doradeck_edit as tde
import test_map_speed as tms

STATES = [{"entity_id": "vacuum.dora_l40", "state": "docked", "attributes": {"selected_map": "MapA"}}]


def serve(tmp_path, map_source, **kw):
    srv = ed.make_server("127.0.0.1", 0, tms.SETTINGS, None, transport=tms.FakeTransport(), snapshot_dir=tmp_path,
                         loader=lambda: json.loads(tde.FIXTURE.read_text("utf-8")), log_dir=tmp_path,
                         map_source=map_source, **kw)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


def test_offline_current_map_lists_floors_at_most_twice_then_not_at_all(tmp_path, monkeypatch):
    list_calls = []
    real_list = ed.list_maps

    def counting_list(*a, **k):
        list_calls.append(1)
        return real_list(*a, **k)

    def ha_down(path, settings):
        raise OSError("Home Assistant is offline in this test")

    monkeypatch.setattr(ed, "list_maps", counting_list)
    monkeypatch.setattr(ed.ds, "ha_get", ha_down)
    srv = serve(tmp_path, lambda: (tms.CAMERA, tms.PNG), cache_dir=tmp_path / "cache")
    try:
        assert tms.call(srv, "/api/map")[0] == 200
        first = len(list_calls)
        assert tms.call(srv, "/api/map")[0] == 200
        second = len(list_calls) - first
    finally:
        srv.shutdown()
        srv.server_close()
    problems = []
    if first > 2:
        problems.append(f"one offline /api/map ran list_maps {first} times (want at most 2)")
    if second != 0:
        problems.append(f"a second /api/map inside the failure window ran list_maps {second} times (want 0)")
    assert not problems, "\n".join(problems)


def test_two_map_requests_inside_the_live_ttl_fetch_the_state_list_once(tmp_path, monkeypatch):
    seen = []

    def ha(path, settings):
        seen.append(path)
        if path == "/api/states":
            return STATES
        raise AssertionError(f"unexpected Home Assistant read: {path}")

    monkeypatch.setattr(ed.ds, "ha_get", ha)
    srv = serve(tmp_path, lambda: (tms.CAMERA, tms.PNG))
    try:
        assert tms.call(srv, "/api/map")[0] == 200
        assert tms.call(srv, "/api/map")[0] == 200
    finally:
        srv.shutdown()
        srv.server_close()
    assert seen.count("/api/states") == 1, f"/api/states fetched {seen.count('/api/states')} times for 2 map requests (want 1)"


def test_apply_builds_the_payload_once(tmp_path, monkeypatch):
    built = []
    real_payload = ed.EditHandler._payload

    def counting_payload(self, state):
        built.append(1)
        return real_payload(self, state)

    t = tde.FakeTransport(True)
    t.live = tde.ROBOT4  # the robot read works: the apply really sends
    s = tde.start(tmp_path, transport=t)
    try:
        tok = tde.csrf_of(s)
        pv = json.loads(tde.call(s, "POST", "/api/preview", tde.DRAFT, {"X-CSRF": tok})[2])
        monkeypatch.setattr(ed.EditHandler, "_payload", counting_payload)
        status, _, _ = tde.call(s, "POST", "/api/apply", dict(tde.DRAFT, confirm=True, plan_id=pv["plan_id"]), {"X-CSRF": tok})
    finally:
        s.shutdown()
        s.server_close()
    assert status == 200 and len(t.sent) == 1
    assert len(built) == 1, f"the apply request built the payload {len(built)} times (want 1)"
