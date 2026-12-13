"""Fixed tray identity for the editor's pystray icon (Windows NIF_GUID).

Without a GUID, Windows 11 keys a notification icon by its exe path, so every pystray icon hosted by
the same pythonw.exe shares one slot and dragging one moves them all. apply_guid gives one icon its
own fixed GUID by wrapping that instance's _message only. pystray and site-packages are never edited.
Off Windows, or on any failure, it logs once and returns False; it never raises.
"""
import ctypes
import sys
import uuid

NIF_GUID = 0x00000020
# Fixed for this icon (uuid4, generated once). Other apps' tray icons carry their own GUIDs.
TRAY_GUID = "359219ac-7f12-48b5-b510-e9b63e716fa4"


def _is_windows():
    return sys.platform == "win32"


def _guid_struct_class():
    # pystray's own GUID type: ctypes only accepts that exact class as NOTIFYICONDATAW.guidItem.
    from pystray._util import win32
    return win32.NOTIFYICONDATAW.GUID


def _guid_value(guid_text):
    raw = uuid.UUID(guid_text).bytes_le  # Data1..Data3 little-endian, then Data4 as-is
    cls = _guid_struct_class()
    return cls(Data1=int.from_bytes(raw[0:4], "little"),
               Data2=int.from_bytes(raw[4:6], "little"),
               Data3=int.from_bytes(raw[6:8], "little"),
               Data4=(ctypes.c_ubyte * 8)(*raw[8:16]))


def apply_guid(icon, guid_text, log=print):
    """Give `icon` the fixed GUID on Windows. True when set; False (logged) when not set."""
    try:
        if not _is_windows():
            return False
        value = _guid_value(guid_text)
        original = icon._message

        def _message(code, flags, **kwargs):
            kwargs["guidItem"] = value
            return original(code, flags | NIF_GUID, **kwargs)

        icon._message = _message
        return True
    except Exception as exc:  # noqa: BLE001 - identity is cosmetic; the icon must still run
        try:
            log(f"Tray identity not set: {type(exc).__name__}: {exc}")
        except Exception:  # noqa: BLE001 - a broken logger (pythonw has no stdout) must not raise either
            pass
        return False
