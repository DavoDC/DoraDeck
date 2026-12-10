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


EXISTING = "5-1-13:00-1111111-1-1-0-0-1124208898,1124208907;12-1-14:00-1000000-1-1-0-0-1124143370"
NEW = "20-1-13:00-0100000-1-1-0-0-1124143369"


class _SyncReadNone:
    """Action-mode transport whose one sync call wrote the list but returned a null read-back. Counts every write."""

    def __init__(self):
        self.writes = []

    def sync(self, ids, value):
        self.writes.append(("sync", value))
        return None

    def delete(self, task_id):
        raise AssertionError("sync replaces the separate delete")

    def send(self, value):
        self.writes.append(("send", value))

    def read(self):
        return EXISTING


def test_null_readback_after_sync_is_not_resent_and_is_unverified(tmp_path):
    t = _SyncReadNone()
    r = w.apply_changes([NEW], [5], EXISTING, t, snapshot_dir=tmp_path, delete_mode="action")
    assert len(t.writes) == 1, f"expected one write, got {t.writes}"
    assert t.writes[0][0] == "sync"
    assert r["verified_unknown"] is True
    assert r["verified"] is False
