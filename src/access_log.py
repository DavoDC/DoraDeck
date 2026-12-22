"""Per-request access log for the editor server: one JSON line per request in data/logs/access.jsonl.

Fields: time (ISO 8601 with offset), ip, method, path (no query string), status, user_agent.
Never written: request bodies, cookies, authorization headers, tokens, query strings.
A logging failure is swallowed here so it can never break a request (the caller also guards).
Rotation: at 20 MB the file moves to .1 and older backups shift up, 3 kept.
"""

import json
import os
import threading
from datetime import datetime
from urllib.parse import urlsplit

CAP_BYTES = 20 * 1024 * 1024
KEEP = 3
MAX_UA = 300
LOOPBACK = ("127.0.0.1", "::1", "::ffff:127.0.0.1")
_lock = threading.Lock()


def client_ip(peer, xff):
    """The forwarded client only when the direct peer is loopback (a local proxy appends the real client as the
    last X-Forwarded-For entry); otherwise the peer itself."""
    if peer in LOOPBACK and xff:
        last = xff.split(",")[-1].strip()
        if last:
            return last
    return peer


def rotate(path, cap=CAP_BYTES, keep=KEEP):
    """Shift path -> .1 -> .2 ... -> .keep once the file reaches cap bytes; the oldest is overwritten."""
    try:
        if os.path.getsize(path) < cap:
            return
    except OSError:
        return
    for i in range(keep, 0, -1):
        src = path if i == 1 else f"{path}.{i - 1}"
        if os.path.exists(src):
            os.replace(src, f"{path}.{i}")


def write(path, rec, cap=CAP_BYTES, keep=KEEP):
    line = json.dumps(rec, ensure_ascii=True, separators=(",", ":")) + "\n"
    with _lock:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        rotate(path, cap, keep)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)


def log_request(path, method, raw_path, status, peer, headers):
    """Append one access line. Never raises. headers may be None (a request that failed before its headers)."""
    try:
        def header(name):
            return headers.get(name) if headers is not None else None

        rec = {
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "ip": client_ip(peer, header("X-Forwarded-For")),
            "method": method or "",
            "path": urlsplit(raw_path or "").path,
            "status": status,
            "user_agent": (header("User-Agent") or "")[:MAX_UA],
        }
        write(path, rec)
    except Exception:
        pass
