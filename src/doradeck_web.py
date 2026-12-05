#!/usr/bin/env python3
"""doradeck_web: read-only local web page for the Dreame L40 Plus robot schedules.

Routes (GET only, there is no write handler and no write call to Home Assistant):
  /              HTML page: robot state, battery, selected map, Sun..Sat schedule grid
  /api/schedule  JSON: decoded tasks, week index, robot state (503 + error when HA is unreachable)
  /api/raw       JSON: raw HA attributes of the vacuum entity

Usage:
  python src/doradeck_web.py                 live, reads config/config.json (ha_url, ha_token, entity_id)
  python src/doradeck_web.py --fixture FILE  saved HA state JSON, offline
  options: --port N (default 8477), --no-browser
The server binds 127.0.0.1 only and refuses any Host header other than localhost or 127.0.0.1.
The token is never printed, logged or rendered.
"""
import argparse
import html
import json
import os
import subprocess
import sys
import time
import urllib.error
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app_icon  # noqa: E402
import dreame_sched as ds  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PORT = 8477
PLACEHOLDER_TOKEN = "YOUR_LONG_LIVED_TOKEN_HERE"
ALL_DAYS = ds.DAY_NAMES  # mask order, Sunday first
DISPLAY_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")  # week starts on Monday on screen


def today_name():
    return datetime.now().strftime("%a")
CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; base-uri 'none'; "
       "form-action 'none'; script-src 'none'; frame-ancestors 'none'")


class SourceError(Exception):
    """Schedule source unavailable. The message never contains the token."""


def _git(args):
    no_window = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    return subprocess.run(["git"] + args, cwd=REPO_ROOT, capture_output=True, text=True, timeout=5,
                          creationflags=no_window).stdout.strip()


def compute_build():
    """Provenance footer facts, computed once at start (WS-034)."""
    try:
        sha = _git(["rev-parse", "--short", "HEAD"]) or "unknown"
        date = _git(["show", "-s", "--format=%cs", "HEAD"]) or "unknown"
        dirty = bool(_git(["status", "--porcelain", "--untracked-files=no"]))
    except (OSError, subprocess.SubprocessError):
        sha, date, dirty = "unknown", "unknown", False
    return {"repo": "DoraDeck", "sha": sha, "date": date, "dirty": dirty}


BUILD = compute_build()


def load_raw_state(settings, fixture=None):
    """Return the HA state object. Only GET of /api/states/<entity> is ever made."""
    if fixture:
        try:
            return json.loads(Path(fixture).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise SourceError(f"Cannot read fixture file ({type(e).__name__})") from None
    token = settings.get("token")
    if not token or token == PLACEHOLDER_TOKEN:
        raise SourceError("ha_token is not set. Put a long-lived token in config/config.json "
                          "(Home Assistant: Profile > Security).")
    try:
        return ds.ha_get("/api/states/" + settings["entity"], settings)
    except urllib.error.HTTPError as e:
        raise SourceError(f"Cannot reach Home Assistant at {settings['url']}: HTTP {e.code}") from None
    except (OSError, ValueError) as e:
        raise SourceError(f"Cannot reach Home Assistant at {settings['url']}: {type(e).__name__}") from None


def _pick(attrs, *needles):
    for k in attrs:
        low = k.lower()
        if all(n in low for n in needles):
            return k
    return None


def _schedule_key(attrs):
    """Live HA: `schedule` is the task list. `scheduled_clean` is a bool flag, so skip non-list/str values."""
    if isinstance(attrs.get("schedule"), (list, str)):
        return "schedule"
    for k, v in attrs.items():
        if "schedul" in k.lower() and isinstance(v, (list, str)):
            return k
    return None


def robot_name(attrs):
    """HA friendly_name repeats the device name ("Dora L40+  Dora L40+"); show it once."""
    words = str(attrs.get("friendly_name") or "").split()
    half = len(words) // 2
    if half and len(words) % 2 == 0 and words[:half] == words[half:]:
        words = words[:half]
    return " ".join(words) or "Dora"


def build_payload(state, entity, source):
    attrs = state.get("attributes", {}) or {}
    sched_key = _schedule_key(attrs)
    rooms = attrs.get("rooms") or {}
    tasks = []
    for t in ds.tasks_from_attribute(attrs.get(sched_key) if sched_key else None):
        try:
            days = ds.repeats_to_days(t["repeats"])
            opts = ds.decode_options(t["options"], rooms)
            decode_error = None
        except (ValueError, KeyError, TypeError):
            days, decode_error = [], "undecodable"
            opts = {"global": False, "rooms": [], "room_count": 0, "flags": None}
        tasks.append({
            "id": t["id"], "enabled": t["enabled"], "invalid": t["invalid"], "time": t["time"],
            "days": days, "once": t["once"], "map_id": t["map_id"], "suction": t["suction"],
            "water": t["water"], "global": opts["global"], "rooms": opts["rooms"],
            "room_count": opts["room_count"], "flags": opts["flags"], "decode_error": decode_error,
        })
    tasks.sort(key=lambda x: (x["time"], x["id"]))
    week = {d: [t["id"] for t in tasks if d in t["days"]] for d in ALL_DAYS}
    offline = str(state.get("state")).lower() in ("unavailable", "unknown") or sched_key is None
    return {
        "ok": True,
        "offline": offline,
        "source": source,
        "entity": entity,
        "schedule_attribute": sched_key,
        "robot": {
            "state": state.get("state"),
            "name": robot_name(attrs),
            "battery": attrs.get("battery", attrs.get("battery_level")),
            "selected_map": attrs.get("selected_map"),
        },
        "tasks": tasks,
        "week": week,
        "build": BUILD,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }


def error_payload(message, entity):
    return {"ok": False, "error": message, "entity": entity, "build": BUILD,
            "generated_at": datetime.now().isoformat(timespec="seconds")}


def _task_label(t):
    if t["invalid"]:
        return "Invalid"
    return "On" if t["enabled"] else "Off"


def render_page(payload):
    e = html.escape
    build = payload["build"]
    footer = (f'<footer>DoraDeck &middot; {e(build["sha"])} &middot; {e(build["date"])} '
              f'&middot; generated {e(payload.get("generated_at", ""))}</footer>')
    head = ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="refresh" content="30">'
            '<link rel="icon" href="/favicon.ico" sizes="any">'
            '<title>DoraDeck</title><style>' + CSS + '</style></head><body>')
    top = ('<header><h1>DoraDeck</h1><a class="btn" href="/">Refresh</a>'
           '<span class="muted">auto-refresh every 30 s &middot; read only</span></header>')
    if not payload["ok"]:
        return (head + top + '<section class="error"><h2>Cannot read the robot</h2>'
                f'<p>{e(payload["error"])}</p><p class="muted">Entity {e(payload["entity"])}</p>'
                '</section>' + footer + '</body></html>')
    r = payload["robot"]
    battery = "unknown" if r["battery"] is None else f'{e(str(r["battery"]))}%'
    selected = "unknown" if r["selected_map"] is None else e(str(r["selected_map"]))
    status = (f'<section class="status"><div><span class="k">State</span> {e(str(r["state"]))}</div>'
              f'<div><span class="k">Battery</span> {battery}</div>'
              f'<div><span class="k">Selected map</span> {selected}</div>'
              f'<div><span class="k">Entity</span> {e(payload["entity"])}</div>'
              f'<div><span class="k">Source</span> {e(payload["source"])}</div></section>')
    cols = []
    by_id = {t["id"]: t for t in payload["tasks"]}
    for day in DISPLAY_DAYS:
        cards = []
        for tid in payload["week"][day]:
            t = by_id[tid]
            if t["global"]:
                rooms = ('<div class="warn">Global cleaning (all rooms)</div>')
            else:
                names = ", ".join(e(x["name"]) for x in t["rooms"]) or "no rooms decoded"
                rooms = f'<div class="rooms">{names}</div>'
            once = ' <span class="tag">once</span>' if t["once"] else ""
            cards.append(
                f'<article class="card {"off" if not t["enabled"] else ""}">'
                f'<div class="time">{e(t["time"])}<span class="tag {_task_label(t).lower()}">'
                f'{_task_label(t)}</span>{once}</div>{rooms}'
                f'<div class="meta">task {t["id"]} &middot; suction {e(str(t["suction"]))} '
                f'&middot; room count {t["room_count"]}</div></article>')
        empty = "schedule unknown" if payload.get("offline") else "no tasks"
        body = "".join(cards) or f'<div class="empty">{empty}</div>'
        cls = "day today" if day == today_name() else "day"
        cols.append(f'<div class="{cls}"><h3>{day}</h3>{body}</div>')
    banner = ('<section class="error"><h2>Robot offline</h2><p>Home Assistant cannot reach the robot, '
              'so its schedule is unknown (not empty). Check the robot has Wi-Fi.</p></section>'
              if payload.get("offline") else "")
    grid = banner + f'<section class="week">{"".join(cols)}</section>'
    return head + top + status + grid + footer + '</body></html>'


CSS = """
body{margin:0;background:#12151b;color:#e6e9ef;font:14px/1.4 system-ui,Segoe UI,sans-serif}
header{display:flex;gap:16px;align-items:center;padding:14px 20px;background:#1b1f27;border-bottom:1px solid #2a303c}
h1{font-size:18px;margin:0}
.btn{background:#2c6fd6;color:#fff;text-decoration:none;padding:6px 12px;border-radius:6px}
.muted{color:#8b93a3}
.status{display:flex;gap:24px;flex-wrap:wrap;padding:12px 20px;background:#161a21}
.k{color:#8b93a3;margin-right:6px}
.week{display:grid;grid-template-columns:repeat(7,minmax(150px,1fr));gap:10px;padding:14px 20px}
.day{background:#1b1f27;border:1px solid #2a303c;border-radius:8px;padding:8px;min-height:120px}
.day.today{border-color:#3d7be0;box-shadow:0 0 0 1px #3d7be0}
.day h3{margin:0 0 8px;color:#8ab4ff;font-size:14px}
.card{background:#232936;border-radius:6px;padding:8px;margin-bottom:8px;border-left:3px solid #3fb950}
.card.off{border-left-color:#6e7681;opacity:.7}
.time{font-size:18px;font-weight:600}
.tag{font-size:11px;margin-left:6px;padding:1px 6px;border-radius:4px;background:#2a303c;color:#c9d1d9}
.tag.on{background:#1f3d2a;color:#7ee2a0}
.tag.off{background:#2a303c;color:#8b93a3}
.tag.invalid{background:#4a1f1f;color:#ffa198}
.warn{color:#f0b429;background:#3a2f12;border-radius:4px;padding:4px 6px;margin:6px 0}
.rooms{margin:6px 0}
.meta{color:#8b93a3;font-size:12px}
.empty{color:#8b93a3}
.error{margin:20px;padding:16px;border:1px solid #f85149;background:#2d1517;border-radius:8px}
footer{padding:12px 20px;color:#8b93a3;font-size:12px;border-top:1px solid #2a303c;margin-top:14px}
"""


class DoraHandler(BaseHTTPRequestHandler):
    settings = None
    fixture = None
    server_version = "DoraDeck"

    def log_message(self, fmt, *args):
        sys.stderr.write(f"{datetime.now():%H:%M:%S} {self.command} {self.path.split('?')[0]} "
                         f"{args[1] if len(args) > 1 else ''}\n")

    def _send(self, status, ctype, body):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status, obj):
        self._send(status, "application/json; charset=utf-8", json.dumps(obj, indent=2, default=str))

    def _host_ok(self):
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in (f"localhost:{port}", f"127.0.0.1:{port}")

    def _entity(self):
        return self.settings["entity"]

    def _state(self):
        try:
            return load_raw_state(self.settings, self.fixture), None
        except SourceError as e:
            return None, str(e)

    def do_GET(self):
        if not self._host_ok():
            self._send(403, "text/plain; charset=utf-8", "forbidden host\n")
            return
        path = self.path.split("?")[0]
        if path == "/":
            state, err = self._state()
            payload = error_payload(err, self._entity()) if err else self._payload(state)
            self._send(200, "text/html; charset=utf-8", render_page(payload))
        elif path == "/favicon.ico":
            self._send(200, "image/x-icon", app_icon.ico_bytes())
        elif path == "/api/schedule":
            state, err = self._state()
            if err:
                self._json(503, error_payload(err, self._entity()))
            else:
                self._json(200, self._payload(state))
        elif path == "/api/raw":
            state, err = self._state()
            if err:
                self._json(503, error_payload(err, self._entity()))
            else:
                self._json(200, state)
        else:
            self._send(404, "text/plain; charset=utf-8", "not found\n")

    def _payload(self, state):
        return build_payload(state, self._entity(), "fixture" if self.fixture else "home_assistant")


def make_server(host, port, settings, fixture):
    """Loopback server. Port 0 asks the OS for a free port (tests)."""
    if host != "127.0.0.1":
        raise ValueError("doradeck_web binds 127.0.0.1 only")
    handler = type("BoundDoraHandler", (DoraHandler,), {"settings": settings, "fixture": fixture})
    return ThreadingHTTPServer((host, port), handler)


def main(argv):
    t0 = time.time()
    ap = argparse.ArgumentParser(description="DoraDeck read-only schedule page")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--fixture", help="saved HA state JSON (offline)")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--no-pause", action="store_true", help="launcher flag from run.bat; ignored here")
    args = ap.parse_args(argv[1:])
    settings = ds.load_settings()
    try:
        srv = make_server("127.0.0.1", args.port, settings, args.fixture)
    except OSError as e:
        print(f"[fail] cannot bind 127.0.0.1:{args.port} ({type(e).__name__}); "
              f"is it in use? Pass --port N.")
        return 1
    url = f"http://localhost:{args.port}/"
    mode = f"fixture {args.fixture}" if args.fixture else "live Home Assistant"
    print(f"[start] {datetime.now():%Y-%m-%d %H:%M:%S} DoraDeck {BUILD['sha']} ({BUILD['date']})")
    print(f"[ready] {url}  mode: {mode}  startup {time.time() - t0:.2f}s  (Ctrl+C to stop)")
    if not args.no_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        print(f"[end] {datetime.now():%Y-%m-%d %H:%M:%S} stopped after {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
