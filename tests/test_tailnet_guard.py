"""Tailnet guard (TAIL-1, TAIL-2, TAIL-4): a tailscale serve request is accepted for the owner only.

Every request here goes to 127.0.0.1 (the bind never moves); the serve shape is faked with headers.
Raw http.client is used so a header can be sent twice, which urllib cannot do.
"""
import http.client
import json
import re
import threading

import pytest

import doradeck_edit as ed
import tailnet_guard as tg
from test_doradeck_edit import FIXTURE, SETTINGS, FakeTransport

OWNER = "you@example.com"
TAIL_IP = "100.64.0.2"
SERVE_HOST = "dora.example.ts.net"


def write_allowlist(path, text):
    path.write_text(text, encoding="utf-8")
    return path


def refusal(body):
    """The 'refused' value of a JSON refusal, or None when the key is absent. A plain-text body is not JSON, so it fails here."""
    return json.loads(body).get("refused")


@pytest.fixture
def allow(tmp_path):
    return write_allowlist(tmp_path / "tailnet.json", json.dumps({"allowed_logins": [OWNER]}))


@pytest.fixture
def srv(tmp_path, allow):
    s = ed.make_server("127.0.0.1", 0, SETTINGS, str(FIXTURE), transport=FakeTransport(False), snapshot_dir=tmp_path,
                       loader=lambda: json.loads(FIXTURE.read_text("utf-8")), log_dir=tmp_path, tailnet_path=allow)
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def raw(s, method, path, headers, body=None):
    """headers is a list of (name, value) pairs so a header can appear twice."""
    port = s.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in headers:
            conn.putheader(k, v)
        if body is not None:
            data = json.dumps(body).encode()
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(len(data)))
            conn.endheaders(data)
        else:
            conn.endheaders()
        r = conn.getresponse()
        return r.status, r.read().decode("utf-8", "replace")
    finally:
        conn.close()


def serve_headers(port, host=None, login=OWNER, xff=TAIL_IP, extra=()):
    """The header set tailscale serve sends for an owner device (login present, one XFF, tailnet Host)."""
    h = [("Host", host or f"{SERVE_HOST}:{port}")]
    if xff is not None:
        h.append(("X-Forwarded-For", xff))
    if login is not None:
        h.append(("Tailscale-User-Login", login))
    h.extend(extra)
    return h


def local_headers(port):
    return [("Host", f"localhost:{port}")]


def token(s):
    return s.RequestHandlerClass.csrf


# ---- the shape table (GET /) -------------------------------------------------------------------

SHAPES = [
    # (id, headers-builder, expected status, expected viewer)
    ("local", lambda p: local_headers(p), 200, "local"),
    ("owner-via-serve", lambda p: serve_headers(p), 200, "tailnet"),
    ("owner-via-serve-short-name", lambda p: serve_headers(p, host=f"dora:{p}"), 200, "tailnet"),
    ("owner-via-serve-tailnet-ip-host", lambda p: serve_headers(p, host=f"{TAIL_IP}:{p}"), 200, "tailnet"),
    ("tagged-via-serve-no-login", lambda p: serve_headers(p, login=None), 403, None),
    ("foreign-login", lambda p: serve_headers(p, login="other@example.com"), 403, None),
    ("funnel", lambda p: serve_headers(p, extra=[("Tailscale-Funnel-Request", "1")]), 403, None),
    ("forged-xff-localhost-host", lambda p: [("Host", f"localhost:{p}"), ("X-Forwarded-For", TAIL_IP),
                                              ("Tailscale-User-Login", OWNER)], 403, None),
    ("forged-login-non-tailnet-host", lambda p: serve_headers(p, host=f"evil.example:{p}"), 403, None),
    ("rebinding-host-evil", lambda p: [("Host", f"evil.example:{p}")], 403, None),
    ("non-tailnet-xff", lambda p: serve_headers(p, xff="192.0.2.3"), 403, None),
    ("two-xff-values", lambda p: serve_headers(p, extra=[("X-Forwarded-For", TAIL_IP)]), 403, None),
    ("forwarded-header", lambda p: serve_headers(p, extra=[("Forwarded", "for=100.64.0.3")]), 403, None),
    ("x-real-ip", lambda p: serve_headers(p, extra=[("X-Real-IP", TAIL_IP)]), 403, None),
    ("via-header", lambda p: serve_headers(p, extra=[("Via", "1.1 tailscale")]), 403, None),
    ("x-forwarded-host-differs", lambda p: serve_headers(p, extra=[("X-Forwarded-Host", "evil.example")]), 403, None),
    ("x-forwarded-host-equal", lambda p: serve_headers(p, extra=[("X-Forwarded-Host", f"{SERVE_HOST}:{p}")]), 200, "tailnet"),
    ("host-wrong-port", lambda p: serve_headers(p, host=f"{SERVE_HOST}:1"), 403, None),
]


@pytest.mark.parametrize("sid,build,status,viewer", SHAPES, ids=[s[0] for s in SHAPES])
def test_shape_table_get(srv, sid, build, status, viewer):
    port = srv.server_address[1]
    code, body = raw(srv, "GET", "/", build(port))
    assert code == status, sid
    if viewer == "tailnet":
        assert re.search(r'<span class="pill viewer"[^>]*>remote</span>', body), sid
    elif viewer == "local":
        assert "remote</span>" not in body, sid


# ---- POST gates --------------------------------------------------------------------------------

def test_post_without_token_is_refused_over_serve(srv):
    port = srv.server_address[1]
    code, body = raw(srv, "POST", "/api/clear-order", serve_headers(port), body={})
    assert code == 403 and refusal(body) == "csrf"


def test_post_with_token_and_matching_origin_passes_the_gates(srv):
    port = srv.server_address[1]
    h = serve_headers(port) + [("X-CSRF", token(srv)), ("Origin", f"https://{SERVE_HOST}:{port}")]
    code, body = raw(srv, "POST", "/api/clear-order", h, body={})
    # a gate refusal is JSON with a "refused" key; anything else got past the gates
    assert refusal(body) is None, body


def test_post_with_foreign_origin_is_refused_over_serve(srv):
    port = srv.server_address[1]
    h = serve_headers(port) + [("X-CSRF", token(srv)), ("Origin", "http://evil.example")]
    code, body = raw(srv, "POST", "/api/clear-order", h, body={})
    assert code == 403 and refusal(body) == "origin"


def test_post_with_localhost_origin_is_refused_over_serve(srv):
    port = srv.server_address[1]
    h = serve_headers(port) + [("X-CSRF", token(srv)), ("Origin", f"http://localhost:{port}")]
    code, body = raw(srv, "POST", "/api/clear-order", h, body={})
    assert code == 403 and refusal(body) == "origin"


def test_post_over_serve_with_https_origin_passes_the_gates(srv):
    port = srv.server_address[1]
    h = serve_headers(port) + [("X-CSRF", token(srv)), ("Origin", f"https://{SERVE_HOST}:{port}")]
    code, body = raw(srv, "POST", "/api/clear-order", h, body={})
    assert refusal(body) is None, body


def test_post_over_serve_with_http_origin_is_refused(srv):
    port = srv.server_address[1]
    h = serve_headers(port) + [("X-CSRF", token(srv)), ("Origin", f"http://{SERVE_HOST}:{port}")]
    code, body = raw(srv, "POST", "/api/clear-order", h, body={})
    assert code == 403 and refusal(body) == "origin"


def test_refusal_logs_the_check_but_never_the_login_or_the_token(srv, capsys):
    port = srv.server_address[1]
    h = serve_headers(port, login=OWNER) + [("X-CSRF", "wrong-token"), ("Origin", f"https://{SERVE_HOST}:{port}")]
    code, body = raw(srv, "POST", "/api/clear-order", h, body={})
    err = capsys.readouterr().err
    assert code == 403 and refusal(body) == "csrf"
    lines = [ln for ln in err.splitlines() if "refused POST /api/clear-order" in ln]
    assert len(lines) == 1 and "csrf" in lines[0], err
    assert f"origin=https://{SERVE_HOST}:{port}" in lines[0] and f"host={SERVE_HOST}:{port}" in lines[0], lines[0]
    assert OWNER not in err and "wrong-token" not in err and token(srv) not in err


# ---- /__log stays loopback only -----------------------------------------------------------------

def test_log_via_serve_is_403(srv):
    port = srv.server_address[1]
    h = serve_headers(port) + [("X-CSRF", token(srv)), ("Origin", f"https://{SERVE_HOST}:{port}")]
    code, body = raw(srv, "POST", "/__log", h, body={"msg": "x"})
    assert code == 403 and refusal(body) == "loopback-only"


def test_log_local_still_answers_204(srv):
    port = srv.server_address[1]
    h = local_headers(port) + [("X-CSRF", token(srv)), ("Origin", f"http://localhost:{port}")]
    code, _ = raw(srv, "POST", "/__log", h, body={"msg": "x"})
    assert code == 204


@pytest.mark.parametrize("extra", [[("X-Forwarded-For", TAIL_IP)], [("Via", "1.1 x")], [("X-Real-IP", TAIL_IP)],
                                   [("Forwarded", "for=1")], [("Tailscale-Funnel-Request", "1")]])
def test_log_refuses_every_proxy_header_even_on_localhost(srv, extra):
    port = srv.server_address[1]
    h = local_headers(port) + extra + [("X-CSRF", token(srv)), ("Origin", f"http://localhost:{port}")]
    code, _ = raw(srv, "POST", "/__log", h, body={"msg": "x"})
    assert code == 403


# ---- allowlist: fail closed --------------------------------------------------------------------

@pytest.mark.parametrize("name,text", [
    ("empty-list", json.dumps({"allowed_logins": []})),
    ("malformed-json", "{not json"),
    ("not-an-object", json.dumps(["you@example.com"])),
    ("logins-not-a-list", json.dumps({"allowed_logins": OWNER})),
    ("non-string-entry", json.dumps({"allowed_logins": [OWNER, 7]})),
    ("blank-file", ""),
])
def test_empty_or_malformed_allowlist_refuses_every_tailnet_request(tmp_path, name, text):
    path = write_allowlist(tmp_path / "tailnet.json", text)
    s = ed.make_server("127.0.0.1", 0, SETTINGS, str(FIXTURE), transport=FakeTransport(False), snapshot_dir=tmp_path,
                       loader=lambda: json.loads(FIXTURE.read_text("utf-8")), log_dir=tmp_path, tailnet_path=path)
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        port = s.server_address[1]
        assert raw(s, "GET", "/", serve_headers(port))[0] == 403, name
        assert raw(s, "GET", "/", local_headers(port))[0] == 200, name
    finally:
        s.shutdown()
        s.server_close()


def test_missing_allowlist_refuses_every_tailnet_request(tmp_path):
    s = ed.make_server("127.0.0.1", 0, SETTINGS, str(FIXTURE), transport=FakeTransport(False), snapshot_dir=tmp_path,
                       loader=lambda: json.loads(FIXTURE.read_text("utf-8")), log_dir=tmp_path,
                       tailnet_path=tmp_path / "absent.json")
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        assert raw(s, "GET", "/", serve_headers(s.server_address[1]))[0] == 403
    finally:
        s.shutdown()
        s.server_close()


# ---- classify() as a unit ----------------------------------------------------------------------

def test_classify_local_needs_a_local_host_and_no_proxy_header():
    assert tg.classify({"Host": "localhost:8478"}, "127.0.0.1", [OWNER], 8478) == "local"
    assert tg.classify({"Host": "127.0.0.1:8478"}, "127.0.0.1", [], 8478) == "local"
    assert tg.classify({"Host": "localhost:9999"}, "127.0.0.1", [], 8478) is None
    assert tg.classify({"Host": "localhost:8478", "Via": "x"}, "127.0.0.1", [], 8478) is None


def test_classify_tailnet_needs_a_loopback_peer():
    h = {"Host": f"{SERVE_HOST}:8478", "X-Forwarded-For": TAIL_IP, "Tailscale-User-Login": OWNER}
    assert tg.classify(h, "127.0.0.1", [OWNER], 8478) == "tailnet"
    assert tg.classify(h, "::1", [OWNER], 8478) == "tailnet"
    assert tg.classify(h, "192.0.2.9", [OWNER], 8478) is None


def test_classify_accepts_the_fd7a_tailnet_v6_address():
    h = {"Host": f"{SERVE_HOST}:8478", "X-Forwarded-For": "fd7a:115c:a1e0::2", "Tailscale-User-Login": OWNER}
    assert tg.classify(h, "127.0.0.1", [OWNER], 8478) == "tailnet"


def test_classify_refuses_localhost_as_a_tailnet_host():
    h = {"Host": "localhost:8478", "X-Forwarded-For": TAIL_IP, "Tailscale-User-Login": OWNER}
    assert tg.classify(h, "127.0.0.1", [OWNER], 8478) is None


def test_classify_none_allowlist_refuses():
    h = {"Host": f"{SERVE_HOST}:8478", "X-Forwarded-For": TAIL_IP, "Tailscale-User-Login": OWNER}
    assert tg.classify(h, "127.0.0.1", None, 8478) is None
    assert tg.classify(h, "127.0.0.1", [], 8478) is None


# ---- allowlist loader --------------------------------------------------------------------------

def test_load_allowlist_reads_the_logins(tmp_path):
    p = write_allowlist(tmp_path / "t.json", json.dumps({"allowed_logins": [OWNER]}))
    assert tg.load_allowlist(p) == [OWNER]


def test_load_allowlist_missing_or_bad_is_empty(tmp_path):
    assert tg.load_allowlist(tmp_path / "nope.json") == []
    assert tg.load_allowlist(write_allowlist(tmp_path / "bad.json", "{")) == []


# ---- the page and the tracked files -------------------------------------------------------------

def test_page_has_no_hardcoded_localhost_or_loopback_in_source():
    src = ed.UI_FILE.read_text(encoding="utf-8")
    assert not re.search(r"localhost|127\.0\.0\.1|\[::1\]", src)


@pytest.mark.parametrize("host", ["localhost", None])
def test_served_page_has_no_localhost_or_loopback(srv, host):
    port = srv.server_address[1]
    h = local_headers(port) if host else serve_headers(port)
    code, body = raw(srv, "GET", "/", h)
    assert code == 200
    assert not re.search(r"localhost|127\.0\.0\.1|\[::1\]", body)


def test_tracked_example_uses_example_addresses_only():
    example = json.loads(tg.EXAMPLE_FILE.read_text(encoding="utf-8"))
    assert example == {"allowed_logins": ["you@example.com"]}


def test_gitignore_lists_the_real_allowlist():
    lines = (ed.Path(ed.__file__).resolve().parent.parent / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "config/tailnet.json" in lines


def test_bind_stays_loopback(tmp_path):
    with pytest.raises(ValueError):
        ed.make_server("0.0.0.0", 0, SETTINGS, str(FIXTURE), transport=FakeTransport(False), snapshot_dir=tmp_path)


# ---- hardening from the deep-dive audit -------------------------------------------------------

def test_login_match_ignores_case():
    from tailnet_guard import classify
    h = {"Host": f"{SERVE_HOST}:8478", "X-Forwarded-For": TAIL_IP, "Tailscale-User-Login": OWNER.upper()}
    assert classify(h, "127.0.0.1", [OWNER], port=8478) == "tailnet"


def test_tailnet_post_without_origin_still_needs_csrf(srv):
    port = srv.server_address[1]
    code, body = raw(srv, "POST", "/api/clear-order", serve_headers(port), body={})
    assert code == 403 and refusal(body) == "csrf"


def test_origin_ok_rules():
    def headers(origin=None):
        h = {"Host": f"{SERVE_HOST}:8478"}
        if origin is not None:
            h["Origin"] = origin
        return h
    assert tg.origin_ok(headers(), "tailnet", 8478)  # no Origin: the CSRF token still decides
    assert tg.origin_ok(headers(), "local", 8478)
    assert tg.origin_ok(headers(f"https://{SERVE_HOST}:8478"), "tailnet", 8478)
    assert not tg.origin_ok(headers(f"http://{SERVE_HOST}:8478"), "tailnet", 8478)
    assert tg.origin_ok(headers("http://localhost:8478"), "local", 8478)
    assert not tg.origin_ok(headers("https://localhost:8478"), "local", 8478)
    assert not tg.origin_ok(headers("http://evil.example"), "local", 8478)
    assert not tg.origin_ok(headers("http://evil.example"), "tailnet", 8478)


# ---- Host header: colon, bracket and port checks ----------------------------------------------

def test_host_with_an_extra_colon_is_refused():
    assert tg._split_host("dora.example.ts.net:8478:8478") == (None, None)
    assert tg._split_host("a::8478") == (None, None)
    h = {"Host": f"{SERVE_HOST}:8478:8478", "X-Forwarded-For": TAIL_IP, "Tailscale-User-Login": OWNER}
    assert tg.classify(h, "127.0.0.1", [OWNER], 8478) is None


def test_host_with_an_unclosed_bracket_is_refused():
    assert tg._split_host("[100.64.0.2") == (None, None)
    assert tg._split_host("[::1") == (None, None)
    # port=None is the unit-test path where the port check does not run, so the bracket check must refuse alone
    h = {"Host": "[100.64.0.2", "X-Forwarded-For": TAIL_IP, "Tailscale-User-Login": OWNER}
    assert tg.classify(h, "127.0.0.1", [OWNER]) is None


def test_host_with_text_after_the_bracket_is_refused():
    assert tg._split_host("[::1]x8478") == (None, None)
    h = {"Host": "[::1]x8478", "X-Forwarded-For": TAIL_IP, "Tailscale-User-Login": OWNER}
    assert tg.classify(h, "127.0.0.1", [OWNER], 8478) is None


def test_host_port_must_match_the_server_port():
    h = {"Host": f"{SERVE_HOST}:9999", "X-Forwarded-For": TAIL_IP, "Tailscale-User-Login": OWNER}
    assert tg.classify(h, "127.0.0.1", [OWNER], 8478) is None
    h["Host"] = f"{SERVE_HOST}:8478"
    assert tg.classify(h, "127.0.0.1", [OWNER], 8478) == "tailnet"
    assert tg.classify({"Host": "localhost:9999"}, "127.0.0.1", [], 8478) is None
