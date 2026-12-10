"""Write hardening B: the shared HTTP reply helper, and the no-resend rule for an empty read-back. The transport is always faked."""
import io
import urllib.error

import dreame_write as w


def _http_error(body):
    return urllib.error.HTTPError("http://ha.invalid/x", 500, "HTTP error", {}, io.BytesIO(body))


class _Unreadable(urllib.error.HTTPError):
    def __init__(self):
        super().__init__("http://ha.invalid/x", 500, "HTTP error", {}, None)

    def read(self, *a, **k):
        raise OSError("body gone")


def test_http_reply_returns_a_normal_body_decoded():
    assert w._http_reply(_http_error(b"Entity not found")) == "Entity not found"


def test_http_reply_never_raises_on_undecodable_bytes():
    got = w._http_reply(_http_error(b"ok \xff\xfe end"))
    assert got.startswith("ok ") and got.endswith(" end") and "�" in got


def test_http_reply_returns_empty_when_read_raises():
    assert w._http_reply(_Unreadable()) == ""


def test_http_reply_returns_empty_for_an_error_without_a_body():
    assert w._http_reply(TimeoutError("no reply")) == ""


def test_http_reply_caps_a_huge_body_at_2000_chars():
    got = w._http_reply(_http_error(b"x" * 50000))
    assert len(got) == 2000 and got == "x" * 2000
