"""The editor takes each robot read's source from that read's own call, never from the shared last_read_source.

A concurrent read can overwrite the shared attribute between read() and the editor's check, so the editor must
ask for (raw, source) in one call via read_with_source() when the transport has it."""
import types

import doradeck_edit as ed
from test_dreame_write import EXISTING


class RacyTransport:
    """read_with_source() says "robot" for this call; read() stands in for another thread that sets "ha" afterwards."""
    ENABLED = True

    def __init__(self):
        self.last_read_source = None

    def read_with_source(self):
        return EXISTING, "robot"

    def read(self):
        self.last_read_source = "ha"  # another thread's read overwrote the shared attribute
        return EXISTING


class OldTransport:
    """A fake without read_with_source(): the old read() plus last_read_source pair still applies."""
    ENABLED = True

    def __init__(self):
        self.last_read_source = None

    def read(self):
        self.last_read_source = "ha"
        return EXISTING


def _editor(transport):
    return types.SimpleNamespace(transport=transport, read_cache={"raw": None, "at": 0.0}, read_source=None)


def test_editor_reports_the_per_call_source_not_the_shared_attribute():
    e = _editor(RacyTransport())
    raw = ed.EditHandler._robot_schedule(e)
    assert raw == EXISTING
    assert e.read_source == "robot"


def test_editor_falls_back_to_the_pair_for_fakes_without_read_with_source():
    e = _editor(OldTransport())
    raw = ed.EditHandler._robot_schedule(e)
    assert raw == EXISTING
    assert e.read_source == "ha"
