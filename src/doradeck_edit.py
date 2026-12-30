#!/usr/bin/env python3
"""doradeck_edit: the schedule EDITOR for the Dreame L40 Plus.

The owner edits in the browser (a draft), reviews the exact change, and clicks Send. Claude never needs to.
Routes (loopback only, Host header checked):
  GET  /              the editor page (script allowed only by a per-load nonce)
  GET  /api/state     robot state, rooms, decoded tasks, whether writes are enabled and why not
  GET  /api/plan      the weekly plan from the owner's schedule doc as a draft (or the rooms still missing)
  POST /api/preview   validate a draft, return the exact strings that would be sent (sends nothing)
  POST /api/apply     write the draft. Needs the CSRF header, "confirm": true, a live robot, a non-fixture
                      source and an enabled transport. The server rebuilds every string itself.
A draft is {"adds": [{days,time,rooms}], "edits": [{id,days,time,rooms}], "deletes": [ids]}; rooms are ids in
cleaning order. Writes are ENABLED for the supervised test (dreame_write.ContainerTransport.ENABLED).

Usage: python src/doradeck_edit.py [--fixture FILE] [--port 8478] [--no-browser]
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import access_log  # noqa: E402
import activity_merge as am  # noqa: E402
import app_icon  # noqa: E402
import atomic_io  # noqa: E402
import doradeck_web as web  # noqa: E402
import collector  # noqa: E402
import dreame_sched as ds  # noqa: E402
import dreame_write as dw  # noqa: E402
import edit_core as ec  # noqa: E402
import floor_stamps as fst  # noqa: E402
import launcher  # noqa: E402
import planner  # noqa: E402
import schedule_snapshots as ss  # noqa: E402
import tailnet_guard as tg  # noqa: E402
import tray  # noqa: E402

DEFAULT_PORT = 8478
UI_FILE = Path(__file__).resolve().parent / "editor_ui.html"
LOG_DIR = Path(__file__).resolve().parent.parent / "data" / "logs"
CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "cache"
MAX_BODY = 64 * 1024
DRAIN_LIMIT = 256 * 1024  # a refused POST body is read and dropped up to this before the reply (covers a 200 KB body)
DRAIN_TIMEOUT = 2.0  # seconds: a client that stops sending cannot hold the server
LOG_MAX_BYTES = 512 * 1024  # editor.log is rotated once at startup; a live file cannot be replaced on Windows
SCHEMA = 1
POLL_SECONDS = 30
REMINDER_PICKS = ("lightest", "first")
REMINDER_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
REMINDER_TEXT_MAX = 300
REMINDERS_CONFIG = ds.CONFIG_PATH  # read on every /api/state request, so an edit shows with no restart
# Fixture mode reads only the tracked synthetic examples, never the owner's gitignored files (fixture isolation).
EXAMPLE_CONFIG = ds.CONFIG_PATH.with_name("config.example.json")
EXAMPLE_TAILNET = tg.CONFIG_FILE.with_name("tailnet.example.json")
EXAMPLE_PLANNER = planner.EXAMPLE_FILE
EXAMPLE_PLAN = ds.EXAMPLE_PLAN


def startup_settings(fixture):
    """The Home Assistant settings: the owner's config.json live, the tracked example (or built-in defaults) in fixture mode."""
    return ds.load_settings(EXAMPLE_CONFIG if fixture else ds.CONFIG_PATH)


def load_reminders(fixture=False):
    """The raw "reminders" value from config/config.json, read fresh; [] when the file, key or JSON is missing or broken."""
    try:
        cfg = json.loads((EXAMPLE_CONFIG if fixture else REMINDERS_CONFIG).read_text("utf-8"))
    except (OSError, ValueError):
        return []
    return cfg.get("reminders", []) if isinstance(cfg, dict) else []


def _reminder_text(v):
    return v.strip()[:REMINDER_TEXT_MAX] if isinstance(v, str) else ""


def _reminder_date(v):
    """A YYYY-MM-DD string as a date; anything else is None, which means never done."""
    if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return None
    try:
        return datetime.strptime(v, "%Y-%m-%d").date()
    except ValueError:
        return None


REMINDER_RUN_MIN_AREA = 30.0  # m2: a whole-home run smaller than this was a failed start or a partial clean, not the chore
REMINDER_RUN_MIN_MINUTES = 60.0


def _run_marks_reminder(run, days):
    """A whole-home run that cleaned a real area on one of the reminder's weekdays. Returns its date or None."""
    if not isinstance(run, dict) or run.get("kind") != "Whole home":
        return None
    if (run.get("area_m2") or 0) < REMINDER_RUN_MIN_AREA or (run.get("minutes") or 0) < REMINDER_RUN_MIN_MINUTES:
        return None
    try:
        d = datetime.strptime(str(run.get("start"))[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    return d if d.strftime("%a") in days else None


def reminders_view(raw, today, runs=None):
    """The cleaned reminders for the page. A bad entry is skipped whole, never shown half-valid.
    due_date is last_done + every_days as ISO, or None when never done. today is the page's reference day;
    the stored fields do not depend on it, the page works out the next weekday from it.
    A reminder with "from_runs": "whole_home" takes its last_done from the newest matching whole-home run in the history
    when that is newer than the hand-written date (last_guessed is then True); the config file is never written."""
    if not isinstance(raw, list):
        return []
    out = []
    for e in raw:
        if not isinstance(e, dict):
            continue
        name = _reminder_text(e.get("name"))
        every = e.get("every_days")
        if not name or type(every) is not int or not 1 <= every <= 365:
            continue
        raw_days = e.get("days") if isinstance(e.get("days"), list) else []
        days = []
        for d in raw_days:
            if isinstance(d, str) and d in REMINDER_DAYS and d not in days:
                days.append(d)
        if not days:
            continue
        last = _reminder_date(e.get("last_done"))
        guessed = False
        if e.get("from_runs") == "whole_home":
            seen = [d for d in (_run_marks_reminder(r, days) for r in (runs or [])) if d]
            if seen and (last is None or max(seen) > last):
                last, guessed = max(seen), True
        try:
            due = (last + timedelta(days=every)).isoformat() if last else None
        except OverflowError:  # a date past year 9999 cannot be a reminder
            continue
        out.append({
            "id": _reminder_text(e.get("id")) or name,
            "name": name,
            "every_days": every,
            "days": days,
            "pick": e.get("pick") if e.get("pick") in REMINDER_PICKS else "first",
            "last_done": last.isoformat() if last else None,
            "last_guessed": guessed,
            "steps": _reminder_text(e.get("steps")),
            "due_date": due,
        })
    return out
MAX_PLANS = 200  # a batch fires one preview per room before any send; 20 evicted the early plans
PLAN_TTL = 600  # seconds: an unconfirmed preview id expires after ten minutes (time.monotonic)
_PLANS_LOCK = threading.Lock()  # guards the plan list: a check and its remove must not interleave with a racing request


def floor_label(n):
    """Same display name the page shows: a capital first letter and a trailing Map (the robot stores floor names in lower case)."""
    n = str(n or "")
    return re.sub(r"([a-z])map$", lambda m: m.group(1) + "Map", re.sub(r"^[a-z]", lambda m: m.group(0).upper(), n))


def csp(nonce):
    return (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def plan_id(salt, existing_raw, pv):
    """Names exactly one reviewed change against exactly one robot schedule (single use at apply)."""
    parts = [salt, existing_raw, *[t["string"] for t in pv["new_tasks"]], "|",
             *[e["string"] for e in pv["edits"]], "|", *[str(d["id"]) for d in pv["deletes"]]]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:32]


ROBOT_ONLY_ROUTES = ("/api/apply", "/api/clear-order", "/api/map-switch", "/api/start-clean", "/api/robot-action")


def write_block(handler):
    """Why Send is unavailable right now, or None when it would go through."""
    if handler.fixture:
        return "Showing saved data (fixture mode), so nothing can be sent."
    if not handler.transport.ENABLED:
        return "Sending is switched off in this build. Edit and review work; Send waits for the supervised test."
    if handler.settings.get("allow_writes") is False:
        return 'Sending is off. To let DoraDeck change the robot, set "allow_writes": true in config/config.json and restart.'
    return None


def camera_map(settings, cam):
    """Read-only: one map camera's attributes and PNG from Home Assistant (two GETs, nothing is sent to the robot)."""
    attrs = ds.ha_get("/api/states/" + cam, settings).get("attributes", {})
    req = urllib.request.Request(settings["url"] + "/api/camera_proxy/" + cam,
                                 headers={"Authorization": "Bearer " + settings["token"]})
    with urllib.request.urlopen(req, timeout=15) as r:
        return attrs, r.read()


def ha_map(settings):
    """Read-only: the live floor's map camera."""
    return camera_map(settings, "camera." + settings["entity"].split(".", 1)[1] + "_map")


CURRENT_KEY = "current"
CURRENT_NAME = "Current map"
SAVED_PREFIX = re.compile(r"^(?:.*?saved map)?\s*", re.IGNORECASE)  # drops "<device> Saved Map " too
MAP_TTL = 30
LAST_SEEN_REFRESH = 600  # seconds: an unchanged saved floor or map is rewritten once its saved_at is this old (offline 'last seen')
LIVE_TTL = 5  # seconds the shared states read is reused (floor list, room table)
LIVE_READ_TTL = 1  # seconds one live robot read is reused: Home Assistant changes the position every ~6 s (measured), reads are local and ~30 ms, so a long cache only adds lag


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _xy(p):
    if isinstance(p, dict) and _num(p.get("x")) is not None and _num(p.get("y")) is not None:
        return {"x": p["x"], "y": p["y"]}
    return None


def live_payload(vacuum, cam_attrs, generated_at):
    """The /api/live contract. Camera keys are the Tasshack map camera's real names: vacuum_position is the robot."""
    attrs = (vacuum or {}).get("attributes") or {}
    cam_attrs = cam_attrs or {}
    return {"ok": True, "state": (vacuum or {}).get("state"), "cleaning_time": _num(attrs.get("cleaning_time")),
            "cleaned_area": _num(attrs.get("cleaned_area")), "robot_position": _xy(cam_attrs.get("vacuum_position")),
            "robot_angle": _num((cam_attrs.get("vacuum_position") or {}).get("a")) if isinstance(cam_attrs.get("vacuum_position"), dict) else None,
            "charger_position": _xy(cam_attrs.get("charger_position")), "generated_at": generated_at}


_camera_log_at = [None]  # monotonic time of the last "map camera failed" line: one line per 60 s, not one per poll


def live_read(settings):
    """Read-only: the vacuum state and the map camera's attributes (two GETs, nothing is sent to the robot)."""
    ent = settings["entity"]
    vacuum = ds.ha_get("/api/states/" + ent, settings)
    try:  # the map camera is optional here: a missing or failing camera keeps the robot state, positions null
        reply = ds.ha_get("/api/states/camera." + ent.split(".", 1)[1] + "_map", settings)
        attrs = reply.get("attributes") if isinstance(reply, dict) else None  # valid JSON but not an object: no attributes
        cam = attrs if isinstance(attrs, dict) else {}
    except (OSError, ValueError) as e:  # urllib HTTPError/URLError/timeout; ValueError = a bad JSON reply; SystemExit (no token) still propagates
        cam = {}
        now = time.monotonic()
        if _camera_log_at[0] is None or now - _camera_log_at[0] >= 60:
            _camera_log_at[0] = now
            sys.stderr.write(f"{datetime.now():%H:%M:%S} live read: map camera failed ({type(e).__name__}), positions null\n")
    return live_payload(vacuum, cam, datetime.now().isoformat(timespec="seconds"))


TRAIL_KEEP = 200
_trail = []  # the run's robot path, kept here so a page reload keeps it (the browser used to be the only holder)


def track_trail(payload):
    """Add the robot's position to the run's path while it cleans or returns; the path ends with the run. Adds payload["trail"]."""
    pos = payload.get("robot_position")
    if payload.get("state") not in ("cleaning", "returning"):
        del _trail[:]
    elif pos and (not _trail or _trail[-1] != pos):
        _trail.append({"x": pos["x"], "y": pos["y"]})
        del _trail[:-TRAIL_KEEP]
    payload["trail"] = list(_trail)
    return payload


def active_floor_name(attrs):
    return (attrs or {}).get("selected_map") or CURRENT_NAME


def last_applied_floor(maps, saved):
    """Robot offline: the vacuum reports no selected_map, so the live floor reads 'Current map'. The floor the robot
    last had applied (the saved state) becomes the Active tab, and its saved copy is dropped as the same floor."""
    if not saved or maps[0]["name"] != CURRENT_NAME:
        return maps
    name = active_floor_name(saved[0].get("attributes"))
    if name == CURRENT_NAME:
        return maps
    rest = [m for m in maps[1:] if m["name"].casefold() != name.casefold()]
    return [dict(maps[0], name=name)] + rest


def _saved_name(camera):
    """The floor's name from its camera: the friendly name with 'Saved Map ' stripped, else a map_name attribute."""
    attrs = camera.get("attributes") or {}
    for raw in (attrs.get("map_name"), attrs.get("friendly_name")):
        name = SAVED_PREFIX.sub("", str(raw or "")).strip()
        if name:
            return name
    return ""


def _live_floor_from_saved(states, entity):
    """Name of the saved floor that is the live one: the camera flagged selected, else the single one whose rooms equal the live camera's."""
    dev = entity.split(".", 1)[-1]
    numbered = re.compile(r"^camera\." + re.escape(dev) + r"_map_\d+$")
    saved = [s for s in states if numbered.match(str(s.get("entity_id", "")))]
    flagged = [s for s in saved if (s.get("attributes") or {}).get("selected") is True]
    if len(flagged) == 1:
        return _saved_name(flagged[0])
    live = next((s for s in states if s.get("entity_id") == "camera." + dev + "_map"), {})
    rooms = (live.get("attributes") or {}).get("rooms")
    same = [s for s in saved if rooms and (s.get("attributes") or {}).get("rooms") == rooms]
    return _saved_name(same[0]) if len(same) == 1 else ""


def map_entries(states, entity):
    """The floor list from a /api/states reply: the live floor first, then each saved floor camera by name."""
    vac = next((s for s in states if s.get("entity_id") == entity), {})
    active = active_floor_name(vac.get("attributes"))
    if active == CURRENT_NAME:  # no selected_map (integration reload, offline): the selected saved floor is the live one
        active = _live_floor_from_saved(states, entity) or active
    found = []
    dev = re.escape(entity.split(".", 1)[-1])
    numbered = re.compile(r"^camera\." + dev + r"_map_\d+$")  # the integration's real ids: camera.<device>_map_<n>
    for s in states:
        eid = str(s.get("entity_id", ""))
        if not (eid.startswith("camera.") and ("saved_map" in eid or numbered.match(eid))):
            continue
        name = _saved_name(s)
        if name and name.casefold() != active.casefold():  # a saved copy of the live floor is the same floor
            mid = (s.get("attributes") or {}).get("map_id")
            found.append({"key": eid, "name": name, "active": False,
                          "map_id": int(mid) if isinstance(mid, (int, str)) and str(mid).isdigit() else None})
    found.sort(key=lambda m: (m["name"].casefold(), m["key"]))
    return [{"key": CURRENT_KEY, "name": active, "active": True}] + found


def list_maps(settings, fetch_states=None):
    """Read-only, ONE GET of /api/states (or the server's cached read): the live floor and each saved floor the integration exposes as a camera."""
    states = fetch_states() if fetch_states else ds.ha_get("/api/states", settings)
    return map_entries(states, settings["entity"])


_SHARP = {}


def _sharp(png):
    """The robot's map render is soft; snap it to its main colours once per image and keep the result."""
    key = hash(png)
    if key not in _SHARP:
        if len(_SHARP) > 8:
            _SHARP.clear()
        _SHARP[key] = ec.sharpen_map(png)
    return _SHARP[key]


class UnknownFloor(Exception):
    """A map key that /api/maps did not list. Never turned into a request to Home Assistant."""


READ_TTL = 20  # seconds a robot schedule read is reused (a docker exec plus a cloud login takes seconds); apply drops it
_crop_cache = {}
_erase_cache = {}
_analyse_cache = {}  # planner.analyse output by image bytes + camera + config; a failed analysis is never stored
_UNREAD = object()  # sentinel: saved_state not yet read for this request
_image_cache_lock = threading.Lock()  # guards the dict get/set only; the compute runs outside it, so a simultaneous miss may compute twice
_LOG_EVERY = 60  # seconds before the same HA-outage stderr line is written again
_last_logged = {}  # throttle key -> clock time of the last line written
_log_clock = time.monotonic


def _warn_throttled(key, msg):
    """Write one timestamped stderr line, at most once per _LOG_EVERY seconds per key (an HA outage repeats every poll)."""
    now = _log_clock()
    last = _last_logged.get(key)
    if last is not None and now - last < _LOG_EVERY:
        return
    _last_logged[key] = now
    sys.stderr.write(f"{datetime.now():%H:%M:%S} {msg}" + chr(10))


def erase_cached(png, layout):
    """ec.erase_discs for the icons the integration bakes into the map image, remembered like the crop."""
    discs = ec.map_icon_discs(layout)
    if not discs:
        return png
    key = (hashlib.sha1(png).digest(), tuple(discs))
    with _image_cache_lock:
        got = _erase_cache.get(key)
    if got is None:
        got = ec.erase_discs(png, discs)
        with _image_cache_lock:
            if len(_erase_cache) >= 4:
                _erase_cache.clear()
            _erase_cache[key] = got
    return got


def crop_cached(png, layout):
    """ec.crop_map, remembered by the image bytes and layout so a repeat map request does no pixel work."""
    key = (hashlib.sha1(png).digest(), json.dumps(layout, sort_keys=True, default=str))
    with _image_cache_lock:
        got = _crop_cache.get(key)
    if got is None:
        got = ec.crop_map(png, layout)
        with _image_cache_lock:
            if len(_crop_cache) >= 4:
                _crop_cache.clear()
            _crop_cache[key] = got
    return got


def analysed_cached(cam, png, cfg, folder=None):
    """planner.analyse, remembered by the image bytes, camera and config so a repeat map request does no measuring."""
    try:
        store = json.loads((folder and _cache_get(folder, "areas.json")) or b"{}")
    except ValueError:
        store = {}
    floor = str((cam or {}).get("map_id"))
    last = store.get(floor) or {}  # sizes from the last full map of this floor
    key = (hashlib.sha1(png).digest(), json.dumps(cam, sort_keys=True, default=str), json.dumps(cfg, sort_keys=True, default=str), json.dumps(last, sort_keys=True))
    with _image_cache_lock:
        got = _analyse_cache.get(key)
    if got is None:
        got = planner.analyse(cam, png, cfg, last=last)  # raises when the map cannot be measured: nothing is stored then
        fresh = {n: v["m2"] for n, v in got["areas"].items() if v["source"] == "map"}
        if folder and {**last, **fresh} != last:
            _cache_put(folder, "areas.json", json.dumps({**store, floor: {**last, **fresh}}).encode("utf-8"))
        with _image_cache_lock:
            if len(_analyse_cache) >= 4:
                _analyse_cache.clear()
            _analyse_cache[key] = got
    return got


def keyed_cached(source, ttl=MAP_TTL):
    """Like cached(), with one slot per key so one saved floor never evicts another. Failures are not cached."""
    slots = {}
    locks = {}  # one lock per key: a slow fetch for one floor must not hold up another floor
    registry = threading.Lock()  # guards the locks dict only

    def get(key=None):
        with registry:
            lock = locks.setdefault(key, threading.Lock())
        with lock:
            at, val = slots.get(key, (0.0, None))
            if val is not None and time.monotonic() - at < ttl:
                return val
            val = source(key)
            slots[key] = (time.monotonic(), val)
            return val
    return get


MAPS_FAIL_TTL = 5  # seconds a failed floor-list read is replayed: an offline Home Assistant is asked once per window, not once per call


def failure_remembered(source, ttl=MAPS_FAIL_TTL):
    """Like source, but a failure is re-raised for `ttl` seconds without asking again. Successes pass through uncached."""
    box = {"at": 0.0, "err": None}
    lock = threading.Lock()

    def get(key=None):
        with lock:
            if box["err"] is not None and time.monotonic() - box["at"] < ttl:
                raise box["err"].with_traceback(None)
            box["err"] = None
            try:
                return source(key)
            except Exception as e:
                box["at"], box["err"] = time.monotonic(), e
                raise
    return get


def cached(source, ttl=30):
    """Reuse the last good map for `ttl` seconds: Home Assistant takes seconds to draw it. Failures are not cached."""
    box = {"at": 0.0, "val": None}
    lock = threading.Lock()

    def get():
        with lock:
            if box["val"] is not None and time.monotonic() - box["at"] < ttl:
                return box["val"]
            val = source()
            if len(val) > 2:
                return val  # a dated saved map (robot offline) is never cached, so the live one shows the moment the robot is back
            box["val"] = val
            box["at"] = time.monotonic()
            return val

    def reset():
        with lock:
            box["val"] = None  # after a write, so the next read draws the robot's new map
    get.reset = reset
    return get


def _cache_put(folder, name, data):
    try:
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        atomic_io.atomic_write(folder / name, data)  # whole file or nothing, so a crash never leaves half a cache
    except OSError as e:
        sys.stderr.write(f"{datetime.now():%H:%M:%S} cache write failed: {type(e).__name__}: {e}\n")


def _cache_get(folder, name):
    try:
        return (Path(folder) / name).read_bytes()
    except OSError:
        return None


def save_state(folder, state):
    if folder:
        _cache_put(folder, "state.json", json.dumps({"saved_at": datetime.now().isoformat(timespec="seconds"),
                                                     "state": state}).encode("utf-8"))


NAMES_FILE = "names.json"


def _cam_names(cam):
    """{room id: name} of a map camera's visible rooms."""
    out = {}
    for k, r in ((cam or {}).get("rooms") or {}).items():
        if isinstance(r, dict) and r.get("visibility") != "Hidden" and r.get("name"):
            out[r.get("room_id", k)] = r["name"]
    return out


def load_names(folder):
    """The per-floor room-name store: names.json plus every saved floor camera in the cache (read-only seeds)."""
    store = ec.empty_store()
    if not folder:
        return store
    try:
        d = json.loads(_cache_get(folder, NAMES_FILE) or b"{}")
        for fl, n in (d.get("floors") or {}).items():
            ec.learn_floor(store, fl, n)
        store["map_ids"].update({str(k): v for k, v in (d.get("map_ids") or {}).items()})
    except (ValueError, AttributeError, TypeError) as e:
        sys.stderr.write(f"{datetime.now():%H:%M:%S} load_names: names cache skipped: {type(e).__name__}" + chr(10))
    try:
        for f in sorted(Path(folder).glob("floor-*.json")):
            try:
                body = json.loads(f.read_bytes()) or {}
                attrs = body.get("attrs") or {} if isinstance(body, dict) else {}
            except (OSError, ValueError, AttributeError, TypeError):
                continue  # one unreadable floor file skips that file only
            if not isinstance(attrs, dict):
                continue  # attrs that is a list or a number is not a map: that file only
            name = attrs.get("map_name") or attrs.get("custom_name") or ""
            if name and not name.startswith("Current"):
                ec.learn_floor(store, name, _cam_names(attrs), attrs.get("map_id"))
    except (OSError, ValueError, AttributeError, TypeError) as e:
        sys.stderr.write(f"{datetime.now():%H:%M:%S} load_names: floor cache scan skipped: {type(e).__name__}" + chr(10))
    return store


def save_names(folder, store):
    if folder:
        data = json.dumps(store, sort_keys=True).encode("utf-8")
        if _cache_get(folder, NAMES_FILE) != data:  # only when the content differs from what is on disk
            _cache_put(folder, NAMES_FILE, data)


def _saved_attrs_same(folder, name, attrs):
    """True when the saved cache file already holds these camera attrs and its saved_at is recent enough to skip a rewrite.
    Past LAST_SEEN_REFRESH the file is rewritten anyway, so the offline banner's 'last seen' is at most that old."""
    try:
        d = json.loads(_cache_get(folder, name) or b"null")
    except ValueError:
        return False
    if not (isinstance(d, dict) and d.get("attrs") == attrs):
        return False
    try:
        age = (datetime.now() - datetime.fromisoformat(d.get("saved_at"))).total_seconds()
    except (TypeError, ValueError):
        return False
    return 0 <= age < LAST_SEEN_REFRESH  # a stamp from the future (clock moved back) is not recent: rewrite it


def _save_pair(folder, json_name, png_name, attrs, png):
    """Save a map as two files that must agree: the json carries the PNG's SHA-256 and the PNG is written second.
    A crash between the writes leaves a pair that planner.pair_ok refuses, never new boxes over an old image."""
    digest = planner.png_sha256(png)
    try:
        old = json.loads(_cache_get(folder, json_name) or b"null")
    except ValueError:
        old = None
    if not (isinstance(old, dict) and old.get("png_sha256") == digest and _saved_attrs_same(folder, json_name, attrs)):
        _cache_put(folder, json_name, json.dumps({"saved_at": datetime.now().isoformat(timespec="seconds"),
                                                  "attrs": attrs, "png_sha256": digest}).encode("utf-8"))
    if _cache_get(folder, png_name) != png:
        _cache_put(folder, png_name, png)


def saved_state(folder):
    """(raw state, saved_at) from the last good read, or None."""
    raw = _cache_get(folder, "state.json") if folder else None
    try:
        d = json.loads(raw) if raw else None
    except ValueError:
        return None
    return (d["state"], d["saved_at"]) if isinstance(d, dict) and "state" in d and "saved_at" in d else None


def remembered(source, folder):
    """Wrap a map source: keep the last map that had room boxes, and fall back to it (dated) when the robot gives none."""
    def get():
        got = None
        try:
            got = source()
        except Exception as e:
            sys.stderr.write(f"{datetime.now():%H:%M:%S} live map failed: {type(e).__name__}: {e}\n")
        if got is not None and ec.map_layout(got[0])["rooms"]:
            _save_pair(folder, "map.json", "map.png", got[0], got[1])  # rewrites only what changed
            return got[0], got[1]
        meta, png = _cache_get(folder, "map.json"), _cache_get(folder, "map.png")
        if meta and png:
            try:
                d = json.loads(meta)
                if isinstance(d, dict) and isinstance(d.get("attrs"), dict) and planner.pair_ok(d, png):
                    return d["attrs"], png, d["saved_at"]
            except (ValueError, KeyError, TypeError):
                pass
        if got is None:
            raise OSError("no live map and none saved")
        return got
    return get


def is_png(data):
    """True when the bytes start with the PNG signature. Signature only, no pixel decode: a camera reply without it is refused."""
    return isinstance(data, bytes) and data[:8] == b"\x89PNG\r\n\x1a\n"


def png_size(png):
    if png[:8] != b"\x89PNG\r\n\x1a\n" or len(png) < 24:
        return 0, 0
    return int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")


def no_map():
    raise OSError("saved data has no map")


def _floor_list(server, saved):
    """server._maps_list with the saved_state read shared when the caller has one; stand-ins that take no argument get the default read."""
    return server._maps_list() if saved is _UNREAD else server._maps_list(saved)


def _floor_name(server, key, saved):
    """The name the key's floor has right now, or None when the floor list cannot be read."""
    try:
        return next(m["name"] for m in _floor_list(server, saved) if m["key"] == key or (key == CURRENT_KEY and m["active"]))
    except Exception:
        return None


class EditHandler(BaseHTTPRequestHandler):
    map_source = None
    maps_source = None
    saved_source = None
    settings = None
    fixture = None
    transport = None
    snapshot_dir = None
    loader = None
    cache_dir = None
    history_fixture = None  # a saved history sensor file for fixture mode (none = the sensor reads as absent)
    csrf = ""
    tailnet_path = None  # None = config/tailnet.json
    log_dir = None
    build = None
    timeout = 30  # seconds: a client that stops sending mid-request cannot hold its thread for hours
    plans = None  # preview ids, one copy each (see _plan_add)
    plan_at = None  # preview id -> time.monotonic() of its latest preview
    write_lock = None
    server_version = "DoraDeckEdit"

    def handle_one_request(self):
        self._t0 = time.monotonic()
        super().handle_one_request()

    def log_request(self, code='-', size='-'):
        # stdlib calls this from send_response, so every answer (routes, refusals, send_error) gets one JSON line
        super().log_request(code, size)  # keeps the terminal line from log_message below
        access_log.log_request(str(self._log_folder() / "access.jsonl"), getattr(self, 'command', None),
                               getattr(self, 'path', None), code if isinstance(code, int) else None,
                               self.client_address[0], getattr(self, 'headers', None))

    def log_message(self, fmt, *args):
        # shortcut: two polled routes skip their success line, upgrade when another route is polled
        # command and path are unset when a connection times out before its request line (stdlib log_error), so read them with getattr
        command = getattr(self, "command", None) or "-"
        path = (getattr(self, "path", None) or "-").split("?")[0]
        if (command == "GET" and path in ("/api/state", "/api/live")
                and len(args) > 1 and str(args[1]) in ("200", "204", "304")):
            return
        took = time.monotonic() - getattr(self, "_t0", time.monotonic())
        sys.stderr.write(f"{datetime.now():%H:%M:%S} {command} {path} "
                         f"{args[1] if len(args) > 1 else ''} took {took:.2f}s\n")

    def _send(self, status, ctype, body, nonce="-"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", csp(nonce))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status, obj):
        self._send(status, "application/json; charset=utf-8", json.dumps(obj, default=str))

    def _log_folder(self):
        """Where log lines go: the log_dir the server was given; fixture mode with none uses a temp folder, never the repo data/logs."""
        if self.log_dir:
            return Path(self.log_dir)
        if self.fixture:
            return Path(tempfile.gettempdir()) / "doradeck-fixture-logs"
        return Path(LOG_DIR)

    def _drain_body(self):
        """Read and drop the request body before any reply. Replying with the body unread makes Windows reset the
        socket (WinError 10053), so the client never sees the 403 or 413. A bad or oversize Content-Length reads what
        it can within DRAIN_TIMEOUT, then closes the connection."""
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.close_connection = True
            return
        if n > DRAIN_LIMIT:
            self.close_connection = True
            n = DRAIN_LIMIT
        if n <= 0:
            return
        prev = self.connection.gettimeout()
        deadline = time.monotonic() + DRAIN_TIMEOUT  # one overall deadline for the whole body, not one per read
        try:
            left = n
            while left > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.close_connection = True
                    break
                self.connection.settimeout(remaining)
                chunk = self.rfile.read1(min(left, 65536))  # one raw read: read() would block until the whole chunk arrives
                if not chunk:
                    self.close_connection = True
                    break
                left -= len(chunk)
        except OSError:  # timeout or reset: nothing more to read, reply and close
            self.close_connection = True
        finally:
            self.connection.settimeout(prev)

    def _refuse_post(self, check, error):
        """A refused POST: JSON the page can show, and one stderr line naming the check. Never the login or the CSRF token."""
        path = self.path.split("?")[0]
        sys.stderr.write(f"{datetime.now():%H:%M:%S} refused POST {path}: {check} "
                         f"(origin={self.headers.get('Origin') or '-'} host={self.headers.get('Host') or '-'})\n")
        self._drain_body()
        self._json(403, {"ok": False, "error": error, "refused": check})

    def _snapshot_failed(self, e):
        """A backup that cannot be written stops the change before it is sent. The path stays in the log, not the answer."""
        sys.stderr.write(f"{datetime.now():%H:%M:%S} snapshot not written: {type(e).__name__}: {e}\n")
        self._json(500, {"ok": False, "error": "The backup could not be written, so the change was not sent to Dora."})

    def _viewer(self):
        """'local', 'tailnet' or None (refused). The allowlist is read per request, so an edit to config/tailnet.json applies at once."""
        port = self.server.server_address[1]
        return tg.classify(self.headers, self.client_address[0],
                           tg.load_allowlist(self.tailnet_path or (EXAMPLE_TAILNET if self.fixture else None)), port)

    def _origin_ok(self, viewer):
        return tg.origin_ok(self.headers, viewer, self.server.server_address[1])

    def _state(self):
        if self.loader:
            return self.loader()
        return web.load_raw_state(self.settings, self.fixture)

    def _stale_payload(self, state, saved_at):
        """The last good read, shown dated and read-only while the robot cannot be read."""
        p = self._payload(state)
        p.update(offline=True, stale=True, stale_at=saved_at, writes_enabled=False,
                 write_block=f"Showing the last saved state from {saved_at.replace('T', ' ')}. Sending needs the robot online.")
        return p

    def _payload(self, state):
        p = web.build_payload(state, self.settings["entity"], "fixture" if self.fixture else "home_assistant")
        attrs = state.get("attributes", {}) or {}
        p["rooms"] = ec.rooms_list(attrs)
        if not self.fixture and self.cache_dir and not p.get("schedule_missing") and not p.get("offline"):
            try:
                ss.record(self.cache_dir, p["tasks"])  # remember the plan of this day for the History tab
            except OSError as e:
                sys.stderr.write(f"{datetime.now():%H:%M:%S} schedule snapshot skipped: {type(e).__name__}\n")
        store = load_names(None if self.fixture else self.cache_dir)
        before = json.dumps(store, sort_keys=True)
        ec.learn_attrs(store, attrs)
        if not self.fixture and json.dumps(store, sort_keys=True) != before:
            save_names(self.cache_dir, store)
        for t in p["tasks"]:  # each task is named from its own floor, whichever floor is active
            names = ec.names_for_map(store, t["map_id"])
            for r in t["rooms"]:
                r["name"] = names.get(r["id"], r["name"])
            t["floor"] = ec.floor_of(store, t["map_id"])
        p["floor_names"] = store["floors"]
        p["map_floors"] = store["map_ids"]
        block = write_block(self)
        p["writes_enabled"] = block is None
        p["write_block"] = block
        p["display_days"] = list(ec.DISPLAY_DAYS)
        p["today"] = web.today_name()
        p["ha_device_url"] = ds.device_url(self.settings)
        p["schema"] = SCHEMA
        p["poll_interval"] = POLL_SECONDS
        p["max_tasks"] = ec.MAX_TASKS
        p["build"] = self.build
        raw_rem = load_reminders(self.fixture)
        runs = self._history_runs() if isinstance(raw_rem, list) and any(isinstance(e, dict) and e.get("from_runs") for e in raw_rem) else []
        p["reminders"] = reminders_view(raw_rem, datetime.now().date(), runs)
        return p

    def _history_runs(self):
        """The history runs for a reminder's last-done guess (probe caches the read 30 s); any failure means no runs, never an error."""
        import probe
        try:
            if self.fixture:
                return []
            state, status, _ = probe.fetch_history(self.settings, self.settings["entity"])
            return probe.history_view(state)["runs"] if status == "ok" else []
        except Exception:
            return []

    def _maps_list(self, saved=_UNREAD):
        if self.fixture:  # no Home Assistant in fixture mode: the one floor the fixture shows
            return [{"key": CURRENT_KEY, "name": active_floor_name((self._state() or {}).get("attributes")), "active": True}]
        if saved is _UNREAD:
            saved = saved_state(self.cache_dir)
        return last_applied_floor(self.maps_source(), saved)

    def _source(self, key, saved=_UNREAD):
        """The map for a key: the live floor for 'current'; any other key only if /api/maps listed it as a saved floor."""
        if key == CURRENT_KEY:
            return self.map_source
        if not any(m["key"] == key and not m["active"] for m in _floor_list(self, saved)):
            raise UnknownFloor(key)
        return lambda: self.saved_source(key)

    floor_seen = {"name": None}

    def _saved_rooms(self, strict=False):
        """The active map's rooms as the camera reports them; a failed read is logged and gives no rooms.
        strict=True gives None on a failed read, so a caller can refuse before it writes anything."""
        try:
            rooms = (self.map_source()[0] or {}).get("rooms", {})
            return {k: v for k, v in rooms.items() if isinstance(v, dict)}  # a non-dict entry is no room
        except Exception as e:
            sys.stderr.write(f"{datetime.now():%H:%M:%S} room list unavailable: {type(e).__name__}: {e}\n")
            return None if strict else {}

    def _floor_check(self, maps):
        """A floor switch drops the cached live map at once, so a floor's name never sits over the other floor's picture."""
        name = maps[0]["name"] if maps else None
        seen = self.floor_seen
        if seen["name"] is not None and name != seen["name"]:
            reset = getattr(self.map_source, "reset", None)
            if reset:
                reset()
        seen["name"] = name

    def _maps(self):
        try:
            maps = self._maps_list()
            self._floor_check(maps)
        except Exception as e:  # the page then shows the live floor alone
            sys.stderr.write(f"{datetime.now():%H:%M:%S} floor list unavailable: {type(e).__name__}: {e}\n")
            maps = [{"key": CURRENT_KEY, "name": CURRENT_NAME, "active": True}]
        self._json(200, {"maps": maps})

    def _map(self, path, key):
        saved = None if self.fixture else saved_state(self.cache_dir)  # read once per request, shared by the floor checks below
        floor_before = _floor_name(self, key, saved) if self.cache_dir and not self.fixture else _UNREAD  # the floor the fetch is for
        if key == CURRENT_KEY and path != "/api/map.png":
            try:
                self._floor_check(_floor_list(self, saved))
            except Exception as e:  # the floor list is a guard only; the map still loads
                sys.stderr.write(f"{datetime.now():%H:%M:%S} floor check skipped: {type(e).__name__}: {e}\n")
        try:
            got = self._source(key, saved)()
            cam, png = got[0], got[1]
            stale_at = got[2] if len(got) > 2 else None
        except UnknownFloor:
            self._send(404, "text/plain; charset=utf-8", "no such floor\n")
            return
        except Exception as e:  # plain words for the page, the detail goes to the log
            sys.stderr.write(f"{datetime.now():%H:%M:%S} map unavailable: {type(e).__name__}: {e}\n")
            if path == "/api/map.png":
                self._send(404, "text/plain; charset=utf-8", "no map\n")
            else:
                msg = ("The robot map is not available right now. Check the robot is online." if key == CURRENT_KEY
                       else "That floor's map is not available right now.")
                self._json(200, {"available": False, "rooms": [], "message": msg})
            return
        if not isinstance(cam, dict):  # attributes that are not an object (a JSON list): no map to show, same plain answer
            msg = ("The robot map is not available right now. Check the robot is online." if key == CURRENT_KEY
                   else "That floor's map is not available right now.")
            self._json(200, {"available": False, "rooms": [], "message": msg})
            return
        if not is_png(png):  # the camera answered with bytes that are not a picture: a JSON error, nothing cached
            self._json(502, {"ok": False, "available": False, "rooms": [], "message": "The map picture could not be read."})
            return
        cam, png, stale_at = self._floor_memory(key, cam, png, stale_at, saved, floor_before)
        layout = ec.map_layout(cam)
        shown_png, shown = crop_cached(erase_cached(png, layout), layout)  # the page sees the map without its baked icons or empty border
        if path == "/api/map.png":
            self._send(200, "image/png", _sharp(shown_png))
            return
        w, h = png_size(shown_png)
        out = dict(shown, available=True, w=w, h=h)
        try:  # the room table is a bonus: a planner or config problem must never hide the map
            cfg = self._planner_config()
            live = self._live_table(cam) if key == CURRENT_KEY and not self.fixture else None  # GET only; the robot's own values
            analysis = None
            try:
                analysis = self._analysed(cam, png, cfg)
            except Exception as e:  # no areas, but the saved settings still show
                sys.stderr.write(f"{datetime.now():%H:%M:%S} room table without areas: {type(e).__name__}: {e}\n")
            out["table"] = ec.room_table(cam, analysis, cfg["room_settings"], cfg["cleans_per_week"], cfg["daily_base"], live=live)
        except Exception as e:
            sys.stderr.write(f"{datetime.now():%H:%M:%S} room table without settings: {type(e).__name__}: {e}\n")
            out["table"] = ec.room_table(cam)
        if stale_at:
            out["stale_at"] = stale_at  # the robot gave no layout, so this is the last saved map
        self._json(200, out)

    def _floor_memory(self, key, cam, png, stale_at, saved=_UNREAD, expect=_UNREAD):
        """Per floor, the last camera and picture that had room boxes. Offline the integration serves no rooms for any
        floor, so a floor with none falls back to its own saved copy (dated), never another floor's.
        expect: the floor name read before the live fetch; a floor that changed during the fetch gets no write."""
        if not self.cache_dir or self.fixture:
            return cam, png, stale_at
        name = _floor_name(self, key, saved)
        if name is None or (expect is not _UNREAD and name != expect):
            return cam, png, stale_at  # no floor list, or the floor switched during the fetch: this camera is not this floor's
        if name == CURRENT_NAME:
            return cam, png, stale_at  # floor unknown (robot offline, nothing applied yet): the single-slot fallback stands
        slug = "floor-" + re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
        if ec.map_layout(cam)["rooms"] and not stale_at:
            if not (cam or {}).get("charger_position"):  # the robot's camera drops the dock while cleaning: keep the saved one
                saved_meta, saved_pic = _cache_get(self.cache_dir, slug + ".json"), _cache_get(self.cache_dir, slug + ".png")
                try:  # the dock only from a saved pair whose json belongs to its own picture (planner.pair_ok)
                    d = json.loads(saved_meta) if saved_meta else None
                    dock = d["attrs"].get("charger_position") if saved_pic and planner.pair_ok(d, saved_pic) else None
                except (ValueError, KeyError, AttributeError, TypeError):
                    dock = None
                if dock:
                    cam = dict(cam, charger_position=dock)  # a copy: the caller's camera dict is never mutated
            store = load_names(self.cache_dir)
            ec.learn_floor(store, name, _cam_names(cam), (cam or {}).get("map_id"))
            save_names(self.cache_dir, store)  # writes only when the names changed
            _save_pair(self.cache_dir, slug + ".json", slug + ".png", cam, png)  # rewrites only what changed
            return cam, png, stale_at
        meta, pic = _cache_get(self.cache_dir, slug + ".json"), _cache_get(self.cache_dir, slug + ".png")
        if meta and pic:
            try:
                d = json.loads(meta)
                if isinstance(d, dict) and isinstance(d.get("attrs"), dict) and planner.pair_ok(d, pic):
                    return d["attrs"], pic, d["saved_at"]
            except (ValueError, KeyError, TypeError):
                pass
        return cam, png, stale_at

    def _analysed(self, cam, png, cfg):
        """analysed_cached; when rooms are grey and no size is saved yet, take them from the saved copy of this floor."""
        folder = None if self.fixture else self.cache_dir
        try:
            return analysed_cached(cam, png, cfg, folder)
        except planner.UnmeasuredError:
            if not folder or not self._seed_sizes(cam, folder):
                raise
            return analysed_cached(cam, png, cfg, folder)

    def _seed_sizes(self, cam, folder):
        """Save room sizes from a saved floor camera with the same room names: the integration keeps those fully coloured."""
        def names(c):
            return {r.get("name") for r in ((c or {}).get("rooms") or {}).values() if r.get("visibility") != "Hidden"}
        try:
            # not _maps_list: the floor list drops the live floor's own saved copy, which is the one wanted here
            saved = "camera." + self.settings["entity"].split(".", 1)[-1] + "_map_"
            for eid in sorted(str(x.get("entity_id", "")) for x in self.states_source()):
                if not eid.startswith(saved):
                    continue
                other, png = self.saved_source(eid)[:2]
                if names(other) != names(cam):
                    continue
                sizes = {n: v["m2"] for n, v in planner.measure_areas(other, png).items() if v["m2"] >= 0.05 * v["bbox_m2"]}
                try:
                    store = json.loads(_cache_get(folder, "areas.json") or b"{}")
                except ValueError:
                    store = {}
                floor = str(cam.get("map_id"))
                _cache_put(folder, "areas.json", json.dumps({**store, floor: {**sizes, **(store.get(floor) or {})}}).encode("utf-8"))
                return bool(sizes)
        except Exception as e:  # no saved copy to read: the caller keeps its "not measured" answer
            sys.stderr.write(f"{datetime.now():%H:%M:%S} saved floor sizes unavailable: {type(e).__name__}: {e}\n")
        return False

    def _planner_config(self):
        """The planner values: the owner's planner.json live, the tracked example in fixture mode."""
        return planner.load_config(path=EXAMPLE_PLANNER if self.fixture else None)

    def _plan(self, attrs):
        """The weekly plan draft: balanced by minutes from the robot map, or the plan file when the map cannot be measured."""
        try:
            got = self.map_source()
            cfg = self._planner_config()
            analysis = self._analysed(got[0], got[1], cfg)
            early = {d["day"]: d["early"] for d in analysis["days"]}
            out = ec.plan_edit(attrs, (early, {d["day"]: d["extras"] for d in analysis["days"]}), cfg["room_settings"])
            out["analysis"] = planner.summary(analysis)
        except planner.UnmeasuredError as e:  # no draft at all: the plan file would delete and replace tasks too
            return {"ok": False, "error": f"No plan made: {e}"}
        except Exception as e:  # any map or config problem falls back to the plan file, plainly
            sys.stderr.write(f"{datetime.now():%H:%M:%S} planner unavailable, using the plan file: {type(e).__name__}: {e}\n")
            if self.fixture:  # the example plan only: dreame_sched's import-time BASE_ROOMS is the owner's real plan
                base, extras = ds.load_plan(EXAMPLE_PLAN)
                out = ec.plan_edit(attrs, ({day: list(base) for day in ec.DISPLAY_DAYS}, extras), ds.load_plan_settings(EXAMPLE_PLAN))
            else:
                out = ec.plan_edit(attrs)
            out["analysis"] = None
        if out.get("error"):  # over the robot's task limit: no draft, so the page shows the reason and sends nothing
            return {"ok": False, "error": out["error"]}
        return out

    def _token_missing(self):
        """ha_get exits when no Home Assistant token is set: a plain JSON 503 from any request that reads Home Assistant."""
        sys.stderr.write(f"{datetime.now():%H:%M:%S} Home Assistant token missing\n")
        self._json(503, {"ok": False, "error": "Home Assistant token missing"})

    def do_GET(self):
        try:
            self._get()
        except SystemExit:
            self._token_missing()

    def _get(self):
        viewer = self._viewer()
        if viewer is None:
            self._send(403, "text/plain; charset=utf-8", "forbidden host\n")
            return
        path = self.path.split("?")[0]
        if path == "/":
            nonce = secrets.token_urlsafe(16)
            chip = '<span class="pill viewer" title="Viewed through a trusted remote proxy">remote</span>' if viewer == "tailnet" else ""
            page = (UI_FILE.read_text(encoding="utf-8").replace("{{NONCE}}", nonce).replace("{{CSRF}}", self.csrf)
                    .replace("{{VIEWER}}", chip))
            self._send(200, "text/html; charset=utf-8", page, nonce)
        elif path == "/favicon.ico":
            self._send(200, "image/x-icon", app_icon.ico_bytes())
        elif path in ("/icon-180.png", "/icon-192.png", "/icon-512.png"):
            self._send(200, "image/png", app_icon.png_bytes("touch-" + path[6:9]))
        elif path == "/manifest.webmanifest":
            self._send(200, "application/manifest+json", json.dumps(app_icon.MANIFEST))
        elif path == "/icon.png":
            self._send(200, "image/png", app_icon.png_bytes("app"))
        elif path == "/api/build":
            self._json(200, self.build)
        elif path in ("/api/map", "/api/map.png"):
            self._map(path, parse_qs(urlsplit(self.path).query).get("map", [CURRENT_KEY])[0])
        elif path == "/api/maps":
            self._maps()
        elif path == "/api/live":
            self._live()
        elif path == "/api/history":
            self._history()
        elif path == "/api/activity":
            self._activity()
        elif path in ("/api/state", "/api/plan"):
            saved = saved_state(self.cache_dir)
            try:
                state = self._state()
            except Exception as e:  # a loader failure must not kill the page
                if saved and path == "/api/state":
                    sys.stderr.write(f"{datetime.now():%H:%M:%S} live read failed, serving the saved state: {type(e).__name__}: {e}\n")
                    self._json(200, self._stale_payload(*saved))
                    return
                if isinstance(e, web.SourceError):
                    self._json(503, web.error_payload(str(e), self.settings["entity"]))
                else:
                    self._json(503, web.error_payload(f"cannot read the robot ({type(e).__name__})", self.settings["entity"]))
                return
            if path == "/api/state":
                p = self._payload(state)
                if p["offline"] and saved:
                    self._json(200, self._stale_payload(*saved))
                    return
                if not p["offline"] and not self.fixture:
                    save_state(self.cache_dir, state)
                p["stale"] = False
                self._json(200, p)
            else:
                plan = self._plan(state.get("attributes", {}) or {})
                self._json(503 if plan.get("ok") is False else 200, plan)
        else:
            self._send(404, "text/plain; charset=utf-8", "not found\n")

    def _live(self):
        """Read-only robot snapshot for the map marker. Failures answer ok:false and are never cached."""
        try:
            payload = live_payload(self._state(), {}, datetime.now().isoformat(timespec="seconds")) if self.fixture else self.live_source()
        except Exception as e:  # offline or Home Assistant error: plain text here, the detail goes to the log
            sys.stderr.write(f"{datetime.now():%H:%M:%S} live read failed: {type(e).__name__}: {e}\n")
            self._json(503, {"ok": False, "error": f"cannot read the robot ({type(e).__name__})"})
            return
        self._json(200, payload)

    def _history(self):
        """Read-only cleaning history for the History tab: one GET of the history sensor (30 s cache in probe). Never writes to the robot."""
        import probe
        try:
            if self.cache_dir or self.fixture:
                state, status, reason = probe.read_history(self.settings, self.fixture, self.history_fixture, self.cache_dir,
                                                           datetime.now(), False, False)
            else:  # no cache folder (bare test server): one plain read, nothing saved
                state, status, reason = probe.fetch_history(self.settings, self.settings["entity"])
        except Exception as e:
            sys.stderr.write(f"{datetime.now():%H:%M:%S} history read failed: {type(e).__name__}: {e}\n")
            self._json(503, {"ok": False, "error": f"cannot read the history ({type(e).__name__})"})
            return
        view = probe.history_view(state) if status == "ok" else {"runs": [], "totals": {"area_m2": 0, "minutes": 0, "cycles": 0}}
        versions = ss.load(self.cache_dir) if self.cache_dir and not self.fixture else []
        for r in view["runs"]:  # rooms guessed from the schedule of that day; never for a whole-home run
            g = ss.guess_rooms(versions, r["timestamp"]) if r.get("kind") != "Whole home" else None
            if g and not g["global"]:
                r["guess"] = g
        fst.tag_runs(view["runs"], self._floor_store())
        if self.cache_dir and not self.fixture:
            collector.apply_records(view["runs"], collector.load_runs(self.cache_dir))
        fst.infer_from_rooms(view["runs"], load_names(self.cache_dir)["floors"] if self.cache_dir and not self.fixture else {})
        self._json(200, dict(view, ok=status == "ok", status=status, reason=reason))

    def _floor_store(self):
        """Every floor stamp seen so far (data/cache/floor_stamps.json), plus the ones the saved-floor cameras show now. Any failure gives what is stored."""
        if self.fixture or not self.cache_dir:
            return {}
        try:
            src = getattr(self, "states_source", None)
            states = src() if src else ds.ha_get("/api/states", self.settings)
            return fst.record(self.cache_dir, fst.camera_stamps(states, self.settings["entity"]))
        except Exception as e:
            _warn_throttled("_floor_store", f"floor stamps unavailable: {type(e).__name__}")
            return fst.load(self.cache_dir)

    def _activity(self):
        """Read-only state changes of the last 24 hours for the Overview tab: ONE history GET, cached 60 s in memory. Fixture mode reads nothing."""
        import probe
        now = datetime.now().astimezone()
        if self.fixture:
            self._json(200, {"ok": True, "events": [], "segments": [], "since": None, "note": "fixture mode: no history read"})
            return
        cache = getattr(type(self), "_activity_cache", None)
        if cache and (now - cache[0]).total_seconds() < 60:
            self._json(200, cache[1])
            return
        start = now - timedelta(hours=24)
        try:
            raw = ds.ha_get(probe.activity_path(self.settings["entity"], start.isoformat()), self.settings)
            view = probe.activity_view(raw, now.isoformat())
            try:  # the cleaning history sensor is the record of what the robot did: its runs fill what the entity missed
                hstate, hstatus, _r = probe.fetch_history(self.settings, self.settings["entity"])
                runs = am.run_intervals(hstate) if hstatus == "ok" else []
            except Exception as e:  # history is an extra: the entity-only view still serves
                sys.stderr.write(f"{datetime.now():%H:%M:%S} activity history merge skipped: {type(e).__name__}\n")
                runs = []
            view = dict(am.merge_activity(view, runs, start.isoformat(), now.isoformat()), ok=True, since=start.isoformat())
        except Exception as e:
            sys.stderr.write(f"{datetime.now():%H:%M:%S} activity read failed: {type(e).__name__}: {e}\n")
            self._json(503, {"ok": False, "error": f"cannot read the activity ({type(e).__name__})"})
            return
        type(self)._activity_cache = (now, view)
        self._json(200, view)

    def _too_big(self):
        """An oversize body is 413; a malformed one stays 400 (see _body)."""
        try:
            return int(self.headers.get("Content-Length", "0")) > MAX_BODY
        except ValueError:
            return False

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if n <= 0 or n > MAX_BODY:
            return None
        try:
            d = json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return d if isinstance(d, dict) else None

    def _draft(self, d):
        def as_list(key):  # a non-list value (5, null, "x") counts as no entries
            v = d.get(key)
            return v if isinstance(v, list) else []
        adds = [a for a in as_list("adds") if isinstance(a, dict)]
        edits = [a for a in as_list("edits") if isinstance(a, dict)]
        deletes = list(dict.fromkeys(x for x in as_list("deletes") if isinstance(x, int) and not isinstance(x, bool)))
        return adds, edits, deletes

    def do_POST(self):
        try:
            self._post()
        except SystemExit:
            self._token_missing()

    def _post(self):
        viewer = self._viewer()
        if viewer is None:
            self._refuse_post("viewer", "This device is not allowed to use the editor.")
            return
        if not self._origin_ok(viewer):
            self._refuse_post("origin", "The request came from another website, so it was refused. Reload the editor page and try again.")
            return
        # compared as bytes: compare_digest raises TypeError on a non-ASCII str, which would be a 500 instead of a 403
        if not secrets.compare_digest(self.headers.get("X-CSRF", "").encode("utf-8"), self.csrf.encode("utf-8")):
            self._refuse_post("csrf", "The editor's security token is missing or out of date. Reload the editor page and try again.")
            return
        path = self.path.split("?")[0]
        if path not in ("/api/preview", "/api/apply", "/api/clear-order", "/api/order-by-frequency", "/api/room-edit", "/api/map-switch", "/api/start-clean", "/api/robot-action", "/__log"):
            self._drain_body()  # read the body first, or Windows resets the socket before the 404 arrives
            self._send(404, "text/plain; charset=utf-8", "not found\n")
            return
        if self._too_big():
            self._drain_body()
            self._json(413, {"ok": False, "error": "send a JSON object under 64 KB"})
            return
        d = self._body()
        if d is None:
            self._json(400, {"ok": False, "error": "send a JSON object under 64 KB"})
            return
        if path == "/__log":  # loopback only: any proxy header (so any serve request) is refused
            if viewer != "local":
                self._refuse_post("loopback-only", "This action is only allowed from the PC itself.")
                return
            self._ui_log(d)
            return
        # one door for the opt-in: these routes only exist to reach the robot, so refuse before reading anything
        if self.settings.get("allow_writes") is False and path in ROBOT_ONLY_ROUTES:
            self._json(403, {"ok": False, "error": write_block(self)})
            return
        try:
            state = self._state()
        except Exception as e:
            self._json(503, {"ok": False, "error": f"cannot read the robot ({type(e).__name__})"})
            return
        if path == "/api/clear-order":
            self._clear_order(d, state)
            return
        if path == "/api/order-by-frequency":
            self._order_by_frequency(d, state)
            return
        if path == "/api/room-edit":
            self._room_edit(d, state)
            return
        if path == "/api/map-switch":
            self._map_switch(d, state)
            return
        if path == "/api/start-clean":
            self._start_clean(d, state)
            return
        if path == "/api/robot-action":
            self._robot_action(d, state)
            return
        attrs = state.get("attributes", {}) or {}
        adds, edits, deletes = self._draft(d)
        robot_raw = self._robot_schedule()  # the robot's own list; the HA attribute lags it
        if robot_raw is not None:
            attrs = dict(attrs, schedule=robot_raw)
        rs = d.get("reasons")
        pv = ec.preview(attrs, adds, deletes, edits=edits, reasons=rs if isinstance(rs, dict) else None,
                        names_store=load_names(None if self.fixture else self.cache_dir))
        fallback = robot_raw is None or self.read_source == "ha"  # the robot read failed: attrs are the lossy HA copy
        pv["source"] = "ha" if fallback else "robot"
        sched = attrs.get("schedule")  # the robot's own string when the read worked: sent and reviewed verbatim
        existing_raw = sched if isinstance(sched, str) else ";".join(dw._raw(t) for t in ds.tasks_from_attribute(sched))
        if path == "/api/preview":
            if pv["ok"]:
                pv["plan_id"] = plan_id(self.csrf, existing_raw, pv)
                self._plan_add(pv["plan_id"])
            self._json(200, pv)
            return
        block = write_block(self)
        if block:
            self._json(403, {"ok": False, "error": block})
            return
        if d.get("confirm") is not True:
            self._json(400, {"ok": False, "error": "confirm is required"})
            return
        pid = d.get("plan_id")
        with _PLANS_LOCK:
            self._plan_expire_locked(time.monotonic())
        if not isinstance(pid, str) or pid not in self.plans:
            self._json(400, {"ok": False, "error": "Review the change first (Review changes), then send."})
            return
        p = self._payload(state)  # built once: the payload reads names and reminders, so a second build is wasted work
        if p["offline"] or p["schedule_missing"]:
            self._json(409, {"ok": False, "error": "The robot is offline, so nothing was sent."})
            return
        if not pv["ok"]:
            self._json(400, pv)
            return
        if fallback:  # rebuilding the untouched tasks from the lossy HA copy would change them: refuse before any send
            self._json(409, {"ok": False, "error": "The schedule could not be read from the robot, so nothing was sent. "
                                                  "Try again in a moment."})
            return
        if not self.write_lock.acquire(blocking=False):
            self._json(409, {"ok": False, "error": "Another write is running. Wait for it to finish."})
            return
        try:
            with _PLANS_LOCK:
                used = pid not in self.plans  # consumed by a racing request
                if not used:
                    self.plans.remove(pid)  # single use, even if the write then fails
            if used:
                self._json(400, {"ok": False, "error": "This review was already used. Review again."})
                return
            if plan_id(self.csrf, existing_raw, pv) != pid:
                self._json(409, {"ok": False, "error": "The draft or the robot changed since the review. "
                                                      "Review again."})
                return
            started = time.monotonic()
            try:
                r = dw.apply_changes([t["string"] for t in pv["new_tasks"]], [x["id"] for x in pv["deletes"]],
                                     existing_raw, self.transport,
                                     snapshot_dir=self.snapshot_dir or dw.SNAPSHOT_DIR,
                                     replace_tasks=[e["string"] for e in pv["edits"]], delete_mode="action")
            except OSError as e:
                self._snapshot_failed(e)
                return
            except dw.WriteRefused as e:
                self._send_log(e, pv)
                if e.sent is False:  # refused before any send: the reviewed plan stays valid for a retry
                    self._plan_add(pid)
                self._json(409, {"ok": False, "error": str(e)})
                return
            r["seconds"] = round(time.monotonic() - started, 1)
            self._apply_log(r, pv, existing_raw)
            self._json(200, {"ok": True, **r})
        finally:
            self.read_cache["raw"] = None  # the robot list may have changed: the next read goes to the robot
            self.write_lock.release()

    read_source = None

    def _robot_schedule(self):
        """The robot's raw schedule via transport.read(), or None (use the HA attribute) when read is missing, off or fails."""
        read = getattr(self.transport, "read", None)
        if not callable(read) or not getattr(self.transport, "ENABLED", False):
            return None
        cache = self.read_cache
        if cache["raw"] is not None and time.monotonic() - cache["at"] < READ_TTL:
            self.read_source = "robot"
            return cache["raw"]  # the container expect guard still re-checks the live list at apply time
        per_call = callable(getattr(self.transport, "read_with_source", None))
        try:
            if per_call:  # this call's own (raw, source): a concurrent read cannot overwrite it
                raw, source = self.transport.read_with_source()
            else:
                raw = read()
                source = getattr(self.transport, "last_read_source", None)
            ds.parse_schedule(raw)  # refuse a value the parser cannot read rather than preview from garbage
        except Exception as e:
            sys.stderr.write(f"{datetime.now():%H:%M:%S} robot schedule read failed, using Home Assistant: {type(e).__name__}\n")
            return None
        if not isinstance(raw, str):
            return None
        self.read_source = source or "robot"
        if self.read_source == "robot":  # a Home Assistant fallback is never cached: the next try asks the robot again
            cache["raw"], cache["at"] = raw, time.monotonic()
        return raw

    def _clear_order(self, d, state):
        """Turn the custom cleaning order off so the map shows no numbered badges. Same gates as a send, and the same
        two-step confirm as room-edit: a preview:true call returns the summary and a plan_id, the real call needs it."""
        block = write_block(self)
        if block:
            self._json(403, {"ok": False, "error": block})
            return
        if not self._confirm_gate(d, ["clear-order"], "Turn off Dora's custom cleaning order. The map will show no numbered "
                                  "badges. This is sent to Dora now."):
            return
        if self._payload(state)["offline"]:
            self._json(409, {"ok": False, "error": "The robot is offline, so nothing was changed."})
            return
        if not self.write_lock.acquire(blocking=False):
            self._json(409, {"ok": False, "error": "Another write is running. Wait for it to finish."})
            return
        try:
            rooms = self._saved_rooms(strict=True)
            if rooms is None:  # no map, no undo record: refuse before any write or snapshot
                self._json(409, {"ok": False, "error": "The robot's room map could not be read, so the cleaning order was not changed."})
                return
            previous = {str(k): v.get("order", 0) for k, v in rooms.items()}
            try:
                r = dw.clear_cleaning_order(self.settings, previous, snapshot_dir=self.snapshot_dir or dw.SNAPSHOT_DIR,
                                            post=getattr(self, "order_post", None))
            except OSError as e:
                self._snapshot_failed(e)
                return
            except dw.WriteRefused as e:
                self._send_log(e, {"new_tasks": [], "edits": [], "deletes": []})
                self._json(409, {"ok": False, "error": str(e)})
                return
            reset =getattr(self.map_source, "reset", None)
            if reset:
                reset()  # the next map read draws the robot's new map, not the 30 second old one
            self._json(200, {"ok": True, **r})
        finally:
            self.write_lock.release()

    def _order_by_frequency(self, d, state):
        """Set the robot's cleaning order so Daily rooms come first, then 2 a week, then 1 a week. Same gates and
        two-step confirm as clear-order: one Home Assistant call, the old order saved first as the undo record."""
        block = write_block(self)
        if block:
            self._json(403, {"ok": False, "error": block})
            return
        if not self._confirm_gate(d, ["order-by-frequency"], "Order Dora's cleaning by Per week: Daily rooms first, then "
                                  "2 a week, then 1 a week. Rooms keep their current order inside each group. This is sent to Dora now."):
            return
        if self._payload(state)["offline"]:
            self._json(409, {"ok": False, "error": "The robot is offline, so nothing was changed."})
            return
        if not self.write_lock.acquire(blocking=False):
            self._json(409, {"ok": False, "error": "Another write is running. Wait for it to finish."})
            return
        try:
            reset = getattr(self.map_source, "reset", None)
            if reset:
                reset()  # ids and order numbers come from a fresh read
            rooms = self._saved_rooms(strict=True)
            if rooms is None:
                self._json(409, {"ok": False, "error": "The robot's room map could not be read, so the cleaning order was not changed."})
                return
            cfg = self._planner_config()
            rows = ec.room_table({"rooms": rooms}, None, cfg["room_settings"], cfg["cleans_per_week"], cfg["daily_base"])
            ids = ec.frequency_sequence(rows)
            previous = {str(k): v.get("order", 0) for k, v in rooms.items()}
            try:
                r = dw.set_cleaning_sequence(self.settings, ids, previous, snapshot_dir=self.snapshot_dir or dw.SNAPSHOT_DIR,
                                             post=getattr(self, "order_post", None))
            except OSError as e:
                self._snapshot_failed(e)
                return
            except dw.WriteRefused as e:
                self._room_log("(all rooms)", "-", "order", None, "FAILED", getattr(e, "detail", "") or str(e))
                self._send_log(e, {"new_tasks": [], "edits": [], "deletes": []})
                self._json(409, {"ok": False, "error": str(e)})
                return
            self._room_log("(all rooms)", "-", "order", None, "ok", f"by frequency before={previous} now={r}")
            if reset:
                reset()
            self._json(200, {"ok": True, **r})
        finally:
            self.write_lock.release()

    def _plan_add(self, pid):
        """Record a preview id once, stamped now. A repeated preview refreshes the stamp and never adds a second copy."""
        with _PLANS_LOCK:
            self._plan_expire_locked(time.monotonic())
            self._plan_drop_locked(pid)
            self.plans.append(pid)
            self.plan_at[pid] = time.monotonic()
            for old in self.plans[:-MAX_PLANS]:  # evict the oldest past the cap
                self.plan_at.pop(old, None)
            del self.plans[:-MAX_PLANS]

    def _plan_drop_locked(self, pid):
        """Remove every copy of one id. Caller holds _PLANS_LOCK."""
        self.plans[:] = [x for x in self.plans if x != pid]
        self.plan_at.pop(pid, None)

    def _plan_expire_locked(self, now):
        """Drop every preview id older than PLAN_TTL. Caller holds _PLANS_LOCK."""
        for pid in [p for p in self.plans if now - self.plan_at.get(p, now) > PLAN_TTL]:
            self._plan_drop_locked(pid)

    def _confirm_gate(self, d, action, summary):
        """Two-step confirm for a change that reaches the robot. A body with preview:true only returns a plan_id
        (tied to this page's CSRF token and exactly these inputs) and a plain summary; nothing is written.
        The real call must carry that plan_id. Returns True when the caller may go on, False when it already answered."""
        pid = hashlib.sha256("|".join([self.csrf, "edit", json.dumps(action, sort_keys=True, default=str)]).encode("utf-8")).hexdigest()[:32]
        if d.get("preview") is True:
            self._plan_add(pid)
            self._json(200, {"ok": True, "preview": True, "plan_id": pid, "summary": summary})
            return False
        given = d.get("plan_id")
        with _PLANS_LOCK:
            self._plan_expire_locked(time.monotonic())
            ok = isinstance(given, str) and given == pid and pid in self.plans
            if ok:
                self._plan_drop_locked(pid)  # single use: every copy goes, even if the write then fails
        if not ok:
            self._json(400, {"ok": False, "error": "Confirm the change first, then it is sent. Nothing was changed."})
            return False
        return True

    def _room_summary(self, state, name, field, value):
        """Plain words for the confirm dialog: exactly what will change on Dora (and in DoraDeck)."""
        robot = write_block(self) is None and not self._payload(state)["offline"]
        if field == "mode":
            return f"Set {name} to Vac. This is sent to Dora now."
        if field == "order":
            what = "no cleaning order" if value is None else f"cleaning order number {value}"
            return f"Give {name} {what}. This is sent to Dora now and the other rooms' numbers shift."
        label = "the default" if value is None else (ec.SUCTION_NAMES[value] if field == "suction" and value in range(4) else str(value))
        other = "cycles" if field == "suction" else "suction"
        if not robot:
            return f"Set {name} {field} to {label}. Dora is offline or sending is off, so this is saved in DoraDeck only."
        if value is None:
            return f"Set {name} {field} back to the default. Saved in DoraDeck; Dora is not changed."
        return f"Set {name} {field} to {label}. Saved in DoraDeck and sent to Dora now. Her current {other} for this room is kept as she holds it."

    def _weekly_known_rooms(self, key):
        """Room names a weekly count may name on the floor `key`, or None when no room list is known for it (the count is
        then accepted as before). An unknown floor key raises UnknownFloor. The live map and a saved floor use their own rooms."""
        if key == CURRENT_KEY:
            rooms = self._saved_rooms(strict=True) or {}
            return {v.get("name") for v in rooms.values()} or None
        try:  # the floor list is read for this check only: unreadable means the key cannot be verified, so no refusal
            listed = any(m["key"] == key and not m["active"] for m in _floor_list(self, _UNREAD))
        except Exception as e:
            sys.stderr.write(f"{datetime.now():%H:%M:%S} floor list unavailable for weekly check: {type(e).__name__}: {e}\n")
            return None
        if not listed:
            raise UnknownFloor(key)
        try:
            cam = self.saved_source(key)[0]
        except Exception as e:  # the floor's camera could not be read: no list is known, so nothing is refused on it
            sys.stderr.write(f"{datetime.now():%H:%M:%S} saved floor rooms unavailable: {type(e).__name__}: {e}\n")
            return None
        return set(_cam_names(cam).values()) or None

    def _room_edit(self, d, state):
        """One cell of the Map table. Suction and cycles are the plan's own settings (a local file, no robot call).
        Order is the robot's custom cleaning order: one Home Assistant service call with the same gates as a send."""
        name, field, value = d.get("room"), d.get("field"), d.get("value")
        if not isinstance(name, str) or not name or len(name) > 60 or field not in ("suction", "cycles", "order", "weekly", "mode"):
            self._json(400, {"ok": False, "error": "room and field (suction, cycles, order, weekly or mode) are needed"})
            return
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            self._json(400, {"ok": False, "error": "value must be a whole number or null"})
            return
        on_live = parse_qs(urlsplit(self.path).query).get("map", [CURRENT_KEY])[0] == CURRENT_KEY
        rooms = self._saved_rooms(strict=True) if on_live else None  # a saved floor's rooms are not on the live map: not checked here
        if rooms is not None and value is not None and name not in {v.get("name") for v in rooms.values()}:
            self._json(400, {"ok": False, "error": "That room is not on the robot map."})  # before any confirm token, write or robot call
            return
        if field == "weekly":  # a weekly count is kept by room name: only a room of the floor being edited may take one
            try:
                known = self._weekly_known_rooms(parse_qs(urlsplit(self.path).query).get("map", [CURRENT_KEY])[0])
            except UnknownFloor:
                self._json(400, {"ok": False, "error": "That floor is not on the robot map, so nothing was saved."})
                return
            if known is not None and name not in known:
                self._json(400, {"ok": False, "error": "That room is not on the robot map, so nothing was saved."})
                return
        if self.fixture and field in ("suction", "cycles", "weekly") and d.get("preview") is not True:
            self._json(403, {"ok": False, "error": "Fixture mode: nothing is saved."})  # a local save would write the owner's planner.json
            return
        snap_dir = self.snapshot_dir or dw.SNAPSHOT_DIR
        if field == "weekly":
            if d.get("preview") is True:  # a preview saves nothing, as for every other field
                to = "the default" if value is None else value
                self._confirm_gate(d, ["room-edit", name, field, value],
                                   f"Set {name} weekly cleanings to {to}. Saved in DoraDeck only; Dora is not changed.")
                return
            try:
                saved = planner.set_weekly(name, value, backup_dir=snap_dir)
            except planner.PlannerError as e:
                self._json(400, {"ok": False, "error": str(e)})
                return
            except (OSError, ValueError) as e:
                sys.stderr.write(f"{datetime.now():%H:%M:%S} weekly count not saved: {type(e).__name__}: {e}" + chr(10))
                self._json(500, {"ok": False, "error": "The setting could not be saved. See the log for details."})
                return
            self._room_log(name, "-", "weekly", value, "ok", f"saved locally, now {saved.get(name, 1)} (no robot call)")
            self._json(200, {"ok": True, "room": name, "weekly": saved.get(name, 1)})
            return
        floor = parse_qs(urlsplit(self.path).query).get("map", [CURRENT_KEY])[0]
        if not self._confirm_gate(d, ["room-edit", name, field, value, floor], self._room_summary(state, name, field, value)):
            return
        if field in ("suction", "cycles", "order") and parse_qs(urlsplit(self.path).query).get("map", [CURRENT_KEY])[0] != CURRENT_KEY:
            self._json(409, {"ok": False, "error": "Only the floor on the robot can be changed."})
            return
        if field == "mode":  # one-way: DoraDeck only moves a room to Vac. Not stored locally; the robot holds the mode.
            if value != 0:
                self._json(400, {"ok": False, "error": "DoraDeck can only set a room to Vac."})
                return
            if parse_qs(urlsplit(self.path).query).get("map", [CURRENT_KEY])[0] != CURRENT_KEY:
                self._json(409, {"ok": False, "error": "Only the floor on the robot can be set to Vac."})
                return
            block = write_block(self)
            if block:
                self._json(403, {"ok": False, "error": block})
                return
            if self._payload(state)["offline"]:
                self._json(409, {"ok": False, "error": "The robot is offline, so nothing was changed."})
                return
            if not self.write_lock.acquire(blocking=False):
                self._json(409, {"ok": False, "error": "Another write is running. Wait for it to finish."})
                return
            try:
                rooms = self._saved_rooms()
                ids = [str(k) for k, v in rooms.items() if v.get("name") == name]
                if len(ids) != 1:
                    self._json(400, {"ok": False, "error": "That room is not on the robot map."})
                    return
                try:
                    plan = self._planner_config()["room_settings"].get(name, (None, None))
                    live = self._live_fill(name, (None, None))  # the robot's own values win; the plan only fills a gap
                    su, cy = (live[0] if live[0] is not None else plan[0], live[1] if live[1] is not None else plan[1])
                    if su is None or cy is None:  # the robot needs both every call: never invent one
                        self._json(409, {"ok": False, "error": "Current suction and passes are unknown, so the mode was not sent."})
                        return
                    t0 = time.time()
                    res = dw.set_room_cleaning(self.settings, ids[0], su, cy, post=getattr(self, "order_post", None), cleaning_mode=0,
                                               robot_state=(state or {}).get("state"))
                    self._room_log(name, ids[0], "mode", 0, "ok", f"{res.get('body')} status {res.get('status')} in {time.time() - t0:.1f}s")
                except OSError as e:
                    self._snapshot_failed(e)
                    return
                except dw.WriteRefused as e:
                    self._room_log(name, ids[0], "mode", 0, "FAILED", getattr(e, "detail", "") or str(e))
                    self._send_log(e, {"new_tasks": [], "edits": [], "deletes": []})
                    self._json(409, {"ok": False, "error": str(e)})
                    return
                except Exception as e:
                    sys.stderr.write(f"{datetime.now():%H:%M:%S} room mode write failed: {type(e).__name__}: {e}\n")
                    self._room_log(name, ids[0], "mode", 0, "FAILED", f"{type(e).__name__}: {e}")
                    self._json(500, {"ok": False, "error": "The robot could not be updated. See the log for details."})
                    return
                reset = getattr(self.map_source, "reset", None)
                if reset:
                    reset()
                self._json(200, {"ok": True, "room": name, "mode": 0, "mode_name": ec.MODE_NAMES[0], "robot": True})
            finally:
                self.write_lock.release()
            return
        if field != "order":
            try:
                cur = self._planner_config()["room_settings"].get(name, (None, None))
                if value is None:
                    su = cy = None  # back to the robot default for this room
                else:
                    su, cy = (value, cur[1]) if field == "suction" else (cur[0], value)
                saved = planner.set_room_setting(name, su, cy, backup_dir=snap_dir, only=field)
            except planner.PlannerError as e:
                self._json(400, {"ok": False, "error": str(e)})
                return
            except (OSError, ValueError) as e:
                sys.stderr.write(f"{datetime.now():%H:%M:%S} room setting not saved: {type(e).__name__}: {e}\n")
                self._json(500, {"ok": False, "error": "The setting could not be saved. See the log for details."})
                return
            self._room_log(name, "-", field, value, "ok", f"saved locally, was {cur} now {saved.get(name)} (robot call follows if online)")
            out = {"ok": True, "saved": True, "room": name, "suction": saved.get(name, (None, None))[0], "cycles": saved.get(name, (None, None))[1], "robot": False}
            if value is not None and not write_block(self) and not self._payload(state)["offline"]:
                known_pair = None not in cur
                held = list(saved.get(name, cur))  # the merged pair now in the plan file
                live = self._live_fill(name, (None, None))  # what Dora herself holds: the untouched field is hers, not the file's
                pi = 1 if field == "suction" else 0  # index of the field this call does not change
                partner = live[pi] if live[pi] is not None else (held[pi] if known_pair else None)
                cur = (value, partner) if field == "suction" else (partner, value)
                if None in cur:
                    out["warning"] = "Saved in DoraDeck. Set the other value too, then both go to the robot together."
                elif not self.write_lock.acquire(blocking=False):
                    out["warning"] = "Saved in DoraDeck, but another write is running, so the robot was not updated."
                else:
                    ids = []
                    try:  # also set it on the robot, so the Dreame app shows the same value
                        reset = getattr(self.map_source, "reset", None)
                        if reset:
                            reset()  # ids come from a fresh read, never a cache from before a floor change
                        rooms = self._saved_rooms()
                        ids = [k for k, v in rooms.items() if v.get("name") == name]
                        if len(ids) == 1:
                            su, cy = cur
                            t0 = time.time()
                            res = dw.set_room_cleaning(self.settings, ids[0], su, cy, post=getattr(self, "order_post", None),
                                                       robot_state=(state or {}).get("state"))
                            self._room_log(name, ids[0], field, value, "ok", f"{res.get('body')} status {res.get('status')} in {time.time() - t0:.1f}s")
                            out["robot"] = True
                            if reset:
                                reset()
                        else:
                            out["warning"] = "Saved in DoraDeck, but that room is not on the robot map."
                    except dw.WriteRefused as e:
                        self._room_log(name, ids[0] if len(ids) == 1 else "?", field, value, "FAILED", getattr(e, "detail", "") or str(e))
                        self._send_log(e, {"new_tasks": [], "edits": [], "deletes": []})
                        out["warning"] = str(e)
                    except Exception as e:
                        sys.stderr.write(f"{datetime.now():%H:%M:%S} room robot write failed: {type(e).__name__}: {e}" + chr(10))
                        self._room_log(name, ids[0] if len(ids) == 1 else "?", field, value, "FAILED", f"{type(e).__name__}: {e}")
                        out["warning"] = "Saved in DoraDeck, but the robot could not be updated."
                    finally:
                        self.write_lock.release()
            self._json(200, out)
            return
        block = write_block(self)
        if block:
            self._json(403, {"ok": False, "error": block})
            return
        if self._payload(state)["offline"]:
            self._json(409, {"ok": False, "error": "The robot is offline, so nothing was changed."})
            return
        if not self.write_lock.acquire(blocking=False):
            self._json(409, {"ok": False, "error": "Another write is running. Wait for it to finish."})
            return
        try:
            reset = getattr(self.map_source, "reset", None)
            if reset:
                reset()  # ids come from a fresh read, never a cache from before a floor change
            rooms = self._saved_rooms()
            orders = {str(k): v.get("order", 0) for k, v in rooms.items()}
            ids = [str(k) for k, v in rooms.items() if v.get("name") == name]
            if len(ids) != 1 or (value is not None and value < 1):
                self._json(400, {"ok": False, "error": "That room is not on the robot map, or the order number is below 1."})
                return
            try:
                r = dw.set_cleaning_sequence(self.settings, ec.sequence_after(orders, ids[0], value), orders, snapshot_dir=snap_dir,
                                             post=getattr(self, "order_post", None))
            except OSError as e:
                self._snapshot_failed(e)
                return
            except dw.WriteRefused as e:
                self._room_log(name, ids[0], "order", value, "FAILED", getattr(e, "detail", "") or str(e))
                self._send_log(e, {"new_tasks": [], "edits": [], "deletes": []})
                self._json(409, {"ok": False, "error": str(e)})
                return
            self._room_log(name, ids[0], "order", value, "ok", f"before={orders} now={r}")
            reset = getattr(self.map_source, "reset", None)
            if reset:
                reset()
            self._json(200, {"ok": True, **r})
        finally:
            self.write_lock.release()

    def _live_table(self, cam):
        """{room name: (suction, passes)} read from the robot's per-room entities (GET only); {} when nothing can be read."""
        try:  # one read of every state, not two GETs per room; the server shares it for LIVE_TTL (a bare test handler reads it directly)
            src = getattr(self, "states_source", None)
            states = {x.get("entity_id"): x.get("state") for x in (src() if src else ds.ha_get("/api/states", self.settings))}
        except Exception as e:
            _warn_throttled("_live_table", f"_live_table: state list unavailable: {type(e).__name__}")
            states = {}
        read_state = states.get
        out = {}
        for key, r in ((cam or {}).get("rooms") or {}).items():
            try:
                got = ec.live_room_settings(read_state, self.settings["entity"], r.get("room_id", key))
            except (TypeError, ValueError, KeyError):
                continue
            if r.get("name") and got != (None, None):
                out[r["name"]] = got
        return out

    def _live_fill(self, name, cur):
        """Fill the None parts of (suction, cycles) from the robot's per-room entities; unchanged when it cannot be read."""
        try:
            rooms = self._saved_rooms()
            ids = [k for k, v in rooms.items() if v.get("name") == name]
            if len(ids) != 1:
                return cur

            def read_state(eid):
                try:
                    return ds.ha_get("/api/states/" + eid, self.settings).get("state")
                except Exception as e:
                    _warn_throttled("_live_fill", f"_live_fill: entity read skipped: {type(e).__name__}")
                    return None
            su, cy = ec.live_room_settings(read_state, self.settings["entity"], ids[0])
            return (cur[0] if cur[0] is not None else su, cur[1] if cur[1] is not None else cy)
        except Exception as e:
            sys.stderr.write(f"{datetime.now():%H:%M:%S} live room settings unavailable: {type(e).__name__}: {e}" + chr(10))
            return cur

    def _apply_log(self, r, pv, before):
        """One detailed line per send: what was asked, what was written, what the robot holds now, and the difference."""
        try:
            folder = self._log_folder()
            folder.mkdir(parents=True, exist_ok=True)
            with open(folder / "send-log.log", "a", encoding="utf-8") as fh:
                fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} boot {self.build['boot_id']} verified={r.get('verified')} took={r.get('seconds')}s "
                         f"adds={[t['string'] for t in pv.get('new_tasks', [])]} edits={[x['string'] for x in pv.get('edits', [])]} "
                         f"deletes={[x['id'] for x in pv.get('deletes', [])]} | before={before} | sent={r.get('sent')} | "
                         f"read_back={r.get('read_back')} | missing={r.get('missing')} unexpected={r.get('unexpected')} "
                         f"changed={r.get('changed')}" + chr(10))
        except OSError:
            pass  # logging must never hide the real answer from the person

    def _map_switch(self, d, state):
        """Switch Dora to a saved floor. Only a floor /api/maps listed, only while she is docked, one service call, logged."""
        key = d.get("key")
        try:
            floors = self._maps_list()
        except Exception:
            floors = []
        fl = next((m for m in floors if m["key"] == key and not m["active"]), None)
        if fl is None:
            self._json(400, {"ok": False, "error": "That floor is not on the robot, or it is already active."})
            return
        if not self._confirm_gate(d, ["map-switch", key], f"Switch Dora to {floor_label(fl['name'])}. She stays docked and nothing starts cleaning. "
                                  "Her schedule and settings are not changed."):
            return
        block = write_block(self)
        if block:
            self._json(403, {"ok": False, "error": block})
            return
        p = self._payload(state)
        if p["offline"] or (p.get("robot") or {}).get("state") != "docked":
            self._json(409, {"ok": False, "error": "Dora must be docked to switch floors. Nothing was changed."})
            return
        if not self.write_lock.acquire(blocking=False):
            self._json(409, {"ok": False, "error": "Another write is running. Wait for it to finish."})
            return
        try:
            t0 = time.time()
            try:
                res = dw.select_map(self.settings, fl.get("map_id"), post=getattr(self, "order_post", None))
            except OSError as e:
                self._snapshot_failed(e)
                return
            except dw.WriteRefused as e:
                self._room_log(fl["name"], fl.get("map_id"), "floor", fl.get("map_id"), "FAILED", getattr(e, "detail", "") or str(e))
                self._send_log(e, {"new_tasks": [], "edits": [], "deletes": []})
                self._json(409, {"ok": False, "error": str(e)})
                return
            self._room_log(fl["name"], fl.get("map_id"), "floor", fl.get("map_id"), "ok",
                           f"{res.get('body')} status {res.get('status')} in {time.time() - t0:.1f}s (was {[m['name'] for m in floors if m['active']]})")
            reset = getattr(self.map_source, "reset", None)
            if reset:
                reset()
            self._json(200, {"ok": True, "floor": fl["name"]})
        finally:
            self.write_lock.release()

    def _start_clean(self, d, state):
        """Start Dora cleaning the chosen rooms of the ACTIVE floor. Same gates as every robot write: a preview plan_id first,
        sending on, robot online and docked, one write at a time. Room names must be on the active floor, no repeats, no empty list."""
        names = d.get("rooms")
        p = self._payload(state)
        known = {r["name"]: r["id"] for r in p["rooms"]}
        if (not isinstance(names, list) or not 1 <= len(names) <= dw.MAX_START_ROOMS or len(set(map(str, names))) != len(names)
                or any(not isinstance(n, str) or n not in known for n in names)):
            self._json(400, {"ok": False, "error": "Pick one or more rooms on the active floor. Nothing was started."})
            return
        if p["offline"] or (p.get("robot") or {}).get("state") != "docked":
            self._json(409, {"ok": False, "error": "Dora must be docked to start. Nothing was started."})
            return
        what = ", ".join(names)
        if not self._confirm_gate(d, ["start-clean", sorted(names)], f"Dora will leave the dock and clean {what} now, using each room's saved "
                                  "mode, suction and cycles. Clear cables and loose items from the floor first; you can stop her in the Dreame app."):
            return
        block = write_block(self)
        if block:
            self._json(403, {"ok": False, "error": block})
            return
        if not self.write_lock.acquire(blocking=False):
            self._json(409, {"ok": False, "error": "Another write is running. Wait for it to finish."})
            return
        try:
            t0 = time.time()
            ids = [known[n] for n in names]
            try:
                res = dw.clean_segments(self.settings, ids, post=getattr(self, "order_post", None))
            except dw.WriteRefused as e:
                self._room_log(what, ids, "start", ids, "FAILED", getattr(e, "detail", "") or str(e))
                self._json(409, {"ok": False, "error": str(e)})
                return
            self._room_log(what, ids, "start", ids, "ok", f"{res.get('body')} status {res.get('status')} in {time.time() - t0:.1f}s")
            self._json(200, {"ok": True, "rooms": names})
        finally:
            self.write_lock.release()

    def _robot_action(self, d, state):
        """Dock, locate, pause or stop. Same gates as every robot write: preview plan_id, sending on, robot online, a state the action
        fits, one write at a time. One service call, nothing polled."""
        action = d.get("action")
        if action not in dw.ROBOT_ACTIONS:
            self._json(400, {"ok": False, "error": "Unknown action. Nothing was sent."})
            return
        _path, fits, label, _fail = dw.ROBOT_ACTIONS[action]
        p = self._payload(state)
        now = str((p.get("robot") or {}).get("state"))
        if p["offline"]:
            self._json(409, {"ok": False, "error": "Dora is offline. Nothing was sent."})
            return
        if fits is not None and now not in fits:
            self._json(409, {"ok": False, "error": f"That does not fit now: Dora is {now.replace('_', ' ')}. Nothing was sent."})
            return
        if not self._confirm_gate(d, ["robot-action", action], label + "."):
            return
        block = write_block(self)
        if block:
            self._json(403, {"ok": False, "error": block})
            return
        if not self.write_lock.acquire(blocking=False):
            self._json(409, {"ok": False, "error": "Another write is running. Wait for it to finish."})
            return
        try:
            t0 = time.time()
            try:
                res = dw.robot_action(self.settings, action, post=getattr(self, "order_post", None))
            except dw.WriteRefused as e:
                self._room_log("robot", 0, action, action, "FAILED", getattr(e, "detail", "") or str(e))
                self._json(409, {"ok": False, "error": str(e)})
                return
            self._room_log("robot", 0, action, action, "ok", f"{res.get('body')} status {res.get('status')} in {time.time() - t0:.1f}s")
            self._json(200, {"ok": True, "action": action})
        finally:
            self.write_lock.release()

    def _room_log(self, name, rid, field, value, outcome, detail):
        """One detailed line per room write to the robot: who, what, the exact service body, HTTP status and reply."""
        try:
            folder = self._log_folder()
            folder.mkdir(parents=True, exist_ok=True)
            with open(folder / "room-log.log", "a", encoding="utf-8") as fh:
                fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} boot {self.build['boot_id']} {outcome} room={name!r} id={rid} "
                         f"field={field} value={value} | {detail}\n")
        except OSError:
            pass  # logging must never hide the real answer from the person

    def _send_log(self, e, pv):
        """Every refused or failed send leaves a detailed line (reason, technical text, task strings)."""
        try:
            folder = self._log_folder()
            folder.mkdir(parents=True, exist_ok=True)
            strings = [t["string"] for t in pv.get("new_tasks", [])] + [x["string"] for x in pv.get("edits", [])]
            with open(folder / "send-errors.log", "a", encoding="utf-8") as fh:
                fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} boot {self.build['boot_id']} "
                         f"shown: {e} | detail: {getattr(e, 'detail', '') or 'none'} | "
                         f"tasks: {strings} | deletes: {[x['id'] for x in pv.get('deletes', [])]}\n")
        except OSError:
            pass  # logging must never hide the real answer from the person

    def _ui_log(self, d):
        """Browser errors land in a gitignored log (WS-053, WS-055). Capped, one line, never the token."""
        msg = " ".join(str(d.get("msg", "")).split())[:500]
        folder = self._log_folder()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with open(folder / "ui-errors.log", "a", encoding="utf-8") as fh:
                fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} boot {self.build['boot_id']} {msg}\n")
        except OSError:
            pass  # a full or locked disk must not cost the browser its 204; the report is best-effort
        self._send(204, "text/plain; charset=utf-8", "")


class QuietServer(ThreadingHTTPServer):
    """A client that hangs up mid-response (closed tab, probe timeout) is not an error worth a traceback."""

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], ConnectionError):
            return
        super().handle_error(request, client_address)


class QuietServer6(QuietServer):
    """The same handler on ::1. A browser resolves "localhost" to ::1 first; with nothing listening there Windows takes up to
    2 s to refuse each new connection, which made every page and map request feel slow (measured 2026-12-13)."""
    address_family = socket.AF_INET6


def listen_ipv6(srv, port):
    """Best effort: serve the same handler on ::1 too. Returns the second server, or None when IPv6 loopback is unavailable."""
    try:
        srv6 = QuietServer6(("::1", port), srv.RequestHandlerClass)
    except OSError:
        return None
    threading.Thread(target=srv6.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
    return srv6


class OfflineTransport:
    """Fixture mode: nothing is read from or sent to the robot, and Home Assistant is never asked for the schedule."""
    ENABLED = False
    last_read_source = None

    def read(self):
        raise RuntimeError("fixture mode: no robot read")

    def send(self, value):
        raise dw.WriteRefused("fixture mode: sending is refused")

    def delete(self, task_id):
        raise dw.WriteRefused("fixture mode: deleting is refused")


def make_server(host, port, settings, fixture, transport=None, snapshot_dir=None, loader=None, log_dir=None,
                map_source=None, cache_dir=None, maps_source=None, saved_source=None, tailnet_path=None):
    """Loopback server. Port 0 asks the OS for a free port (tests). Fixture mode defaults to an offline transport."""
    if host != "127.0.0.1":
        raise ValueError("doradeck_edit binds 127.0.0.1 only")
    build = dict(web.BUILD, boot_id=uuid.uuid4().hex[:12], started_at=datetime.now().isoformat(timespec="seconds"))
    states = keyed_cached(lambda _k: ds.ha_get("/api/states", settings), LIVE_TTL)  # one states read serves the floor list and the room table
    handler = type("BoundEditHandler", (EditHandler,), {
        "settings": settings, "fixture": fixture, "snapshot_dir": snapshot_dir,
        "map_source": staticmethod(map_source or (no_map if fixture else cached(
            remembered(lambda: ha_map(settings), cache_dir) if cache_dir else (lambda: ha_map(settings))))),
        "maps_source": staticmethod(maps_source or keyed_cached(failure_remembered(lambda _k: list_maps(settings, states)))),
        "states_source": staticmethod(states),
        "saved_source": staticmethod(saved_source or keyed_cached(lambda k: camera_map(settings, k))),
        "live_source": staticmethod(keyed_cached(lambda _k: track_trail(live_read(settings)), LIVE_READ_TTL)),
        "cache_dir": cache_dir,
        "loader": staticmethod(loader) if loader else None,  # a bare function would bind as a method
        "transport": transport if transport is not None else (OfflineTransport() if fixture else dw.ContainerTransport()),
        "read_cache": {"raw": None, "at": 0.0}, "csrf": secrets.token_urlsafe(24), "log_dir": log_dir, "build": build, "plans": [], "plan_at": {},
        "tailnet_path": tailnet_path,
        "write_lock": threading.Lock()})
    return QuietServer((host, port), handler)


def source_snapshot(src_dir=None):
    """mtime of every served source file; two different snapshots mean the code changed."""
    d = Path(src_dir) if src_dir else Path(__file__).resolve().parent
    return {f.name: f.stat().st_mtime_ns for f in d.iterdir() if f.suffix in (".py", ".html")}


def watch_source(on_change, interval=1.0, src_dir=None, stop=None):
    """Poll the source files; call on_change once when any file is added, removed or edited (BL-2 hot reload)."""
    stop = stop or threading.Event()
    base = source_snapshot(src_dir)
    while not stop.wait(interval):
        if source_snapshot(src_dir) != base:
            on_change()
            return


def rotate_log(path, max_bytes=LOG_MAX_BYTES):
    """Startup only: move an oversized log to <name>.1, replacing an older .1. True if rotated. Never raises."""
    path = Path(path)
    try:
        if path.stat().st_size <= max_bytes:
            return False
        os.replace(path, path.with_name(path.name + ".1"))
        return True
    except OSError:
        return False  # a missing or locked log is left alone; startup must not fail over it


def main(argv):
    t0 = time.time()
    ap = argparse.ArgumentParser(description="DoraDeck schedule editor")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--fixture", help="saved HA state JSON (offline, sending always refused)")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--no-pause", action="store_true", help="launcher flag; ignored here")
    ap.add_argument("--watch", action="store_true", help="dev: restart on the latest code when a source file changes (page reloads itself)")
    ap.add_argument("--no-tray", action="store_true", help="no tray icon (also DORADECK_NO_TRAY=1)")
    verbs = ap.add_mutually_exclusive_group()
    verbs.add_argument("--launch", action="store_true", help="start windowless, replace an earlier DoraDeck, open the page")
    verbs.add_argument("--stop", action="store_true", help="stop the DoraDeck editor on the port")
    verbs.add_argument("--check", action="store_true", help="print url, pid, boot id and sha, exit 1 if not running")
    verbs.add_argument("--preflight", action="store_true", help="check config and port, print problems, exit 1 if any")
    verbs.add_argument("--autostart", choices=("on", "off"), help="start the editor at logon (hidden), or stop doing that")
    args = ap.parse_args(argv[1:])
    if args.autostart:
        return launcher.autostart(args.autostart == "on", args.port)
    if args.launch:
        return launcher.launch(args.port, open_browser=not args.no_browser)
    if args.stop:
        return launcher.stop(args.port)
    if args.check:
        line = launcher.check_line(args.port)
        print(line)
        return 0 if line.startswith("running") else 1
    if args.preflight:
        problems = launcher.preflight(args.port)
        print("\n".join(problems) if problems else f"ok: ready to launch on port {args.port}")
        return 1 if problems else 0
    if sys.stdout is None or sys.stderr is None:  # pythonw has no console: log instead of crashing on a print
        log_file = launcher.LOG_PATH.with_name("editor.log")
        log_file.parent.mkdir(parents=True, exist_ok=True)
        rotate_log(log_file)  # before the open below: the file is not yet held, so the replace can succeed
        sys.stdout = sys.stderr = open(log_file, "a", buffering=1, encoding="utf-8")
    settings = startup_settings(bool(args.fixture))
    try:
        srv = make_server("127.0.0.1", args.port, settings, args.fixture,
                          cache_dir=None if args.fixture else CACHE_DIR)
    except OSError as e:
        print(f"[fail] cannot bind 127.0.0.1:{args.port} ({type(e).__name__}); is it in use? Pass --port N.")
        return 1
    srv6 = listen_ipv6(srv, args.port)
    url = f"http://localhost:{args.port}/"
    mode = f"fixture {args.fixture}" if args.fixture else "live Home Assistant"
    print(f"[start] {datetime.now():%Y-%m-%d %H:%M:%S} DoraDeck editor {web.BUILD['sha']} ({web.BUILD['date']})")
    print(f"[ready] {url}  mode: {mode}  sending: "
          f"{'ON' if dw.ContainerTransport.ENABLED and not args.fixture else 'OFF'}  startup {time.time() - t0:.2f}s  (Ctrl+C to stop)")
    if not args.no_browser:
        import webbrowser
        webbrowser.open(url)
    def reload_self():  # the launcher replaces this process with a fresh one on the latest code
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--launch", "--no-browser", "--port", str(args.port)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not args.fixture:
        collector.start(srv.RequestHandlerClass.states_source, CACHE_DIR, settings["entity"])  # keeps floor stamps, events and per-run records while the app runs
    if args.watch:
        threading.Thread(target=watch_source, args=(reload_self,), daemon=True).start()
    if not args.no_tray and tray.requested():
        tray.start(args.port, on_quit=lambda: threading.Thread(target=srv.shutdown, daemon=True).start(), on_reload=reload_self)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        if srv6:
            srv6.shutdown(); srv6.server_close()
        print(f"[end] {datetime.now():%Y-%m-%d %H:%M:%S} stopped after {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
