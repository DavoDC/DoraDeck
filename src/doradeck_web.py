#!/usr/bin/env python3
"""doradeck_web: the data layer shared by the editor and the CLI (no server; the only web page is doradeck_edit).

Reads the vacuum entity from Home Assistant (GET only, no write call) and builds the payload the editor serves:
robot state, decoded tasks, week index, build provenance. The token is never printed, logged or returned.
"""
import http.client
import json
import os
import subprocess
import sys
import urllib.error
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dreame_sched as ds  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER_TOKEN = "YOUR_LONG_LIVED_TOKEN_HERE"
ALL_DAYS = ds.DAY_NAMES  # mask order, Sunday first
DISPLAY_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")  # week starts on Monday on screen


def today_name():
    return datetime.now().strftime("%a")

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
        state = ds.ha_get("/api/states/" + settings["entity"], settings)
    except urllib.error.HTTPError as e:
        raise SourceError(f"Cannot reach Home Assistant at {settings['url']}: HTTP {e.code}") from None
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise SourceError(f"Cannot reach Home Assistant at {settings['url']}: {type(e).__name__}") from None
    if not isinstance(state, dict):  # valid JSON that is a list or null is no state object
        raise SourceError(f"Home Assistant returned no state object for {settings['entity']}")
    return state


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


SETTING_KEYS = ("suction_level", "cleaning_route", "carpet_boost", "intensive_carpet_cleaning", "obstacle_avoidance", "resume_cleaning", "self_clean",
                "auto_empty_mode", "auto_dust_collecting", "auto_drying", "off_peak_charging", "volume", "child_lock",
                "firmware_version", "timezone", "mop_pad_left", "main_brush_left", "side_brush_left", "filter_left", "sensor_dirty_left")


def robot_name(attrs):
    """HA friendly_name repeats the device name ("Dora L40+  Dora L40+"); show it once."""
    words = str(attrs.get("friendly_name") or "").split()
    half = len(words) // 2
    if half and len(words) % 2 == 0 and words[:half] == words[half:]:
        words = words[:half]
    return " ".join(words) or "Dora"


INFO_SCALARS = ("cleaning_time", "cleaned_area", "startup_method", "cleaning_count", "total_cleaned_area", "total_cleaning_time",
                "main_brush_time_left", "side_brush_time_left", "filter_time_left", "sensor_dirty_time_left", "mop_pad_time_left",
                "map_count", "status", "error", "dust_bag_status", "water_tank", "auto_empty_status", "voice_packet_id")


def robot_info(attrs):
    """Scalar facts for the Settings tab. Only the Wi-Fi signal strength is taken from `ap`: never its name, address or IP."""
    info = {k: attrs[k] for k in INFO_SCALARS if isinstance(attrs.get(k), (bool, int, float, str))}
    maps = attrs.get("maps")
    if isinstance(maps, list):
        info["maps"] = [m for m in maps if isinstance(m, str)]
    if isinstance(attrs.get("dnd"), list):
        info["dnd"] = [x for x in attrs["dnd"] if isinstance(x, (str, int, float))]
    ap = attrs.get("ap")
    rssi = ap.get("rssi") if isinstance(ap, dict) else None
    if isinstance(rssi, int) and not isinstance(rssi, bool):
        info["rssi"] = rssi
    return info


def build_payload(state, entity, source):
    attrs = state.get("attributes", {}) or {}
    sched_key = _schedule_key(attrs)
    rooms = attrs.get("rooms") or {}
    tasks = []
    for t in ds.tasks_from_attribute(attrs.get(sched_key) if sched_key else None):
        try:
            days = ds.repeats_to_days(t["repeats"])
            opts = ds.decode_options(t["options"], rooms, attrs.get("selected_map"))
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
    offline = str(state.get("state")).lower() in ("unavailable", "unknown")
    return {
        "ok": True,
        "offline": offline,
        "schedule_missing": sched_key is None,
        "source": source,
        "entity": entity,
        "schedule_attribute": sched_key,
        "robot": {
            "state": state.get("state"),
            "name": robot_name(attrs),
            "battery": attrs.get("battery", attrs.get("battery_level")),
            "selected_map": attrs.get("selected_map"),
            "since": state.get("last_changed") if isinstance(state.get("last_changed"), str) else None,
        },
        "robot_settings": {k: attrs[k] for k in SETTING_KEYS if isinstance(attrs.get(k), (bool, int, float, str))},
        "robot_info": robot_info(attrs),
        "tasks": tasks,
        "week": week,
        "build": BUILD,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }


def error_payload(message, entity):
    return {"ok": False, "error": message, "entity": entity, "build": BUILD,
            "generated_at": datetime.now().isoformat(timespec="seconds")}
