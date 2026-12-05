import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import doradeck_web as web

FIXTURE = Path(__file__).parent / "fixtures" / "ha_state_sample.json"
SECRET = "test-token-XYZ-123"


def settings(url="http://127.0.0.1:1", token=SECRET):
    return {"url": url, "token": token, "entity": "vacuum.dora_l40"}


@pytest.fixture
def server():
    srv = web.make_server("127.0.0.1", 0, settings(), str(FIXTURE))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def get(srv, path, host=None):
    port = srv.server_address[1]
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 headers={"Host": host or f"localhost:{port}"})
    def body_of(resp):
        raw = resp.read()
        return raw if resp.headers.get_content_maintype() == "image" else raw.decode("utf-8")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, dict(r.headers), body_of(r)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), body_of(e)


def test_index_shows_week_grid_rooms_and_global_warning(server):
    status, headers, body = get(server, "/")
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    for day in ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"):
        assert f">{day}<" in body
    assert "Kitchen" in body and "Entrance" in body and "Dining Table" in body
    assert "Global cleaning (all rooms)" in body
    assert "docked" in body and "100" in body
    assert "vacuum.dora_l40" in body
    assert SECRET not in body


def test_api_schedule_decodes_all_fixture_tasks(server):
    status, _, body = get(server, "/api/schedule")
    assert status == 200
    data = json.loads(body)
    assert data["source"] == "fixture"
    assert data["schedule_attribute"] == "schedule"
    assert data["robot"]["battery"] == 100
    assert data["robot"]["selected_map"] == "MapA"
    assert len(data["tasks"]) == 3
    by_id = {t["id"]: t for t in data["tasks"]}
    assert [r["name"] for r in by_id[5]["rooms"]] == ["Kitchen", "Entrance"]
    assert by_id[5]["days"] == ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    assert [r["name"] for r in by_id[12]["rooms"]] == ["Dining Table"]
    assert by_id[12]["days"] == ["Sun"]
    assert by_id[11]["global"] is True and by_id[11]["days"] == ["Mon"]
    assert data["week"]["Sun"] == [5, 12]
    assert data["week"]["Mon"] == [5, 11]
    assert SECRET not in body


def test_api_raw_returns_attributes_without_token(server):
    status, _, body = get(server, "/api/raw")
    assert status == 200
    data = json.loads(body)
    assert data["attributes"]["battery"] == 100
    assert SECRET not in body


def test_security_headers_on_every_response(server):
    _, headers, _ = get(server, "/")
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert "script-src" in headers["Content-Security-Policy"]


def test_favicon_served_and_page_links_it_without_opening_scripts(server):
    status, headers, _ = get(server, "/favicon.ico")
    assert status == 200 and headers["Content-Type"] == "image/x-icon"
    assert "img-src 'self'" in headers["Content-Security-Policy"]
    assert "script-src 'none'" in headers["Content-Security-Policy"]
    assert 'rel="icon"' in get(server, "/")[2]


def test_foreign_host_header_is_refused(server):
    status, _, _ = get(server, "/api/schedule", host="evil.example:80")
    assert status == 403


def test_unknown_path_is_404(server):
    status, _, _ = get(server, "/nope")
    assert status == 404


def test_unreachable_ha_gives_error_panel_not_crash(tmp_path):
    srv = web.make_server("127.0.0.1", 0, settings(url="http://127.0.0.1:1"), None)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        status, _, body = get(srv, "/api/schedule")
        assert status == 503
        data = json.loads(body)
        assert data["ok"] is False and "Cannot reach Home Assistant" in data["error"]
        assert SECRET not in body
        status, _, page = get(srv, "/")
        assert status == 200 and "Cannot reach Home Assistant" in page
        assert SECRET not in page
    finally:
        srv.shutdown()
        srv.server_close()


def test_placeholder_token_is_a_clear_error_and_never_echoed():
    placeholder = "YOUR_LONG_LIVED_TOKEN_HERE"
    with pytest.raises(web.SourceError) as e:
        web.load_raw_state(settings(token=placeholder), None)
    assert "ha_token is not set" in str(e.value)
    assert placeholder not in str(e.value)


def test_provenance_build_has_repo_sha_and_date():
    b = web.BUILD
    assert b["repo"] == "DoraDeck"
    assert b["sha"]
    assert b["date"]


def test_server_defines_no_write_handlers():
    for verb in ("POST", "PUT", "DELETE", "PATCH"):
        assert not hasattr(web.DoraHandler, "do_" + verb), verb


def test_source_has_no_ha_write_call():
    src = Path(web.__file__).read_text(encoding="utf-8")
    assert "api/services" not in src
    assert "data=" not in src
    assert "method=" not in src
    assert "/api/states/" in src


# --- offline robot (BL-7): unavailable must not look like an empty schedule ---

def _offline_state():
    return {"state": "unavailable", "attributes": {"friendly_name": "Dora"}}


def test_unavailable_robot_is_flagged_offline_in_payload():
    p = web.build_payload(_offline_state(), "vacuum.dora_l40", "home_assistant")
    assert p["offline"] is True and p["tasks"] == []


def test_unavailable_robot_page_shows_banner_not_no_tasks():
    page = web.render_page(web.build_payload(_offline_state(), "vacuum.dora_l40", "home_assistant"))
    assert "robot offline" in page.lower()
    assert "no tasks" not in page
    assert "unknown" in page.lower()


def test_online_robot_is_not_flagged_offline():
    state = json.loads(FIXTURE.read_text(encoding="utf-8"))
    p = web.build_payload(state, "vacuum.dora_l40", "fixture")
    assert p["offline"] is False
    assert "robot offline" not in web.render_page(p).lower()


def test_week_starts_on_monday_and_sunday_is_last():
    state = json.loads(FIXTURE.read_text(encoding="utf-8"))
    page = web.render_page(web.build_payload(state, "vacuum.dora_l40", "fixture"))
    order = [page.index(f"<h3>{d}") for d in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")]
    assert order == sorted(order)


def test_today_column_is_marked(monkeypatch):
    state = json.loads(FIXTURE.read_text(encoding="utf-8"))
    monkeypatch.setattr(web, "today_name", lambda: "Wed")
    page = web.render_page(web.build_payload(state, "vacuum.dora_l40", "fixture"))
    assert page.count('class="day today"') == 1
    assert page.index('class="day today"') < page.index("<h3>Wed") < page.index('class="day today"') + 60


def test_schedule_payload_has_robot_name():
    from doradeck_web import build_payload
    import inspect
    assert '"name"' in inspect.getsource(build_payload)


def test_robot_name_collapses_repeated_ha_friendly_name():
    from doradeck_web import robot_name
    assert robot_name({"friendly_name": "Dora L40+  Dora L40+"}) == "Dora L40+"
    assert robot_name({"friendly_name": "Dora"}) == "Dora"
    assert robot_name({}) == "Dora"
