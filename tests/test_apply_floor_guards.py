"""Guards: every apply leaves a send-log line with the read-back verdict, and a floor switch drops the cached live map."""
import json
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_doradeck_edit as t  # noqa: E402

import doradeck_edit as ed  # noqa: E402


def test_apply_writes_a_send_log_line_with_read_back_missing_and_unexpected(tmp_path):
    transport = t.FakeTransport(True)
    transport.live = t.ROBOT4  # the robot read works: the apply really sends
    s = t.start(tmp_path, transport=transport)
    try:
        tok, pid = t.reviewed(s)
        body = dict(t.DRAFT, confirm=True, plan_id=pid)
        status, _, _ = t.call(s, "POST", "/api/apply", body, {"X-CSRF": tok})
        assert status == 200
        assert len(transport.sent) == 1
    finally:
        s.shutdown()
        s.server_close()
    lines = (tmp_path / "send-log.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1, lines
    line = lines[0]
    assert "read_back=" in line and "missing=" in line and "unexpected=" in line, line
    assert "verified=True" in line, line


class FakeMapSource:
    """A live map source that counts reset() calls, as the cached map source does."""

    def __init__(self):
        self.resets = 0

    def __call__(self):
        return ({"rooms": {}}, None)

    def reset(self):
        self.resets += 1


def _handler_like(source):
    # _floor_check only reads floor_seen and map_source from self, so a namespace stands in for the handler
    return types.SimpleNamespace(floor_seen={"name": None}, map_source=source)


def test_floor_switch_resets_the_cached_live_map_but_an_unchanged_floor_does_not():
    src = FakeMapSource()
    h = _handler_like(src)
    check = ed.EditHandler._floor_check
    check(h, [{"name": "Floor A"}])  # first sight of a floor: nothing cached to drop yet
    assert src.resets == 0
    check(h, [{"name": "Floor A"}])  # same floor again: keep the cache
    assert src.resets == 0
    check(h, [{"name": "Floor B"}])  # the floor changed: drop the cached live map
    assert src.resets == 1
    check(h, [{"name": "Floor B"}])  # unchanged again
    assert src.resets == 1
