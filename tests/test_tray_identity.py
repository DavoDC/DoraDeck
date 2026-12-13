"""Tray identity (NIF_GUID): apply_guid gives one pystray icon its own fixed Windows GUID, never raises."""
import ctypes
import types
import uuid

import pytest

import tray_identity as ti

GUID_TEXT = "359219ac-7f12-48b5-b510-e9b63e716fa4"


class FakeIcon:
    """Stands in for pystray.Icon: _message records what would reach Shell_NotifyIcon."""

    def __init__(self):
        self.calls = []

    def _message(self, code, flags, **kwargs):
        self.calls.append((code, flags, kwargs))


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(ti, "_is_windows", lambda: True)


def test_flags_gain_nif_guid_and_guid_item_is_the_fixed_guid(windows):
    pytest.importorskip("pystray._util.win32")
    icon = FakeIcon()
    assert ti.apply_guid(icon, GUID_TEXT, log=lambda m: None) is True
    icon._message(1, 0x2 | 0x4, uID=0)
    code, flags, kwargs = icon.calls[0]
    assert code == 1
    assert flags & ti.NIF_GUID == ti.NIF_GUID
    assert flags & 0x6 == 0x6  # the caller's own flags are kept
    raw = ctypes.string_at(ctypes.byref(kwargs["guidItem"]), 16)
    assert raw == uuid.UUID(GUID_TEXT).bytes_le


def test_real_pystray_message_builds_the_struct_with_the_guid(windows, monkeypatch):
    win32 = pytest.importorskip("pystray._util.win32")
    pystray_win32 = pytest.importorskip("pystray._win32")
    sent = []
    monkeypatch.setattr(win32, "Shell_NotifyIcon", lambda code, data: sent.append((code, data)))
    fake = types.SimpleNamespace(_hwnd=0)
    fake._message = types.MethodType(pystray_win32.Icon._message, fake)
    assert ti.apply_guid(fake, GUID_TEXT, log=lambda m: None) is True
    fake._message(1, win32.NIF_MESSAGE | win32.NIF_ICON)
    code, data = sent[0]
    assert code == 1
    assert data.uFlags & win32.NIF_GUID == win32.NIF_GUID
    assert data.uFlags & win32.NIF_ICON == win32.NIF_ICON
    assert ctypes.string_at(ctypes.byref(data.guidItem), 16) == uuid.UUID(GUID_TEXT).bytes_le


def test_off_windows_is_a_noop(monkeypatch):
    monkeypatch.setattr(ti, "_is_windows", lambda: False)
    icon = FakeIcon()
    original = icon._message
    assert ti.apply_guid(icon, GUID_TEXT, log=lambda m: None) is False
    assert icon._message == original


def test_icon_without_a_message_method_logs_and_does_not_raise(windows):
    logged = []
    assert ti.apply_guid(object(), GUID_TEXT, log=logged.append) is False
    assert logged and "Tray identity not set" in logged[0]


def test_malformed_guid_logs_and_does_not_raise(windows):
    logged = []
    assert ti.apply_guid(FakeIcon(), "not-a-guid", log=logged.append) is False
    assert logged


def test_a_broken_logger_still_does_not_raise(windows):
    def bad_log(msg):
        raise RuntimeError("no stdout under pythonw")

    assert ti.apply_guid(object(), GUID_TEXT, log=bad_log) is False


def test_tray_guid_constant_is_pinned_and_a_uuid4():
    assert ti.TRAY_GUID == GUID_TEXT
    assert uuid.UUID(ti.TRAY_GUID).version == 4
