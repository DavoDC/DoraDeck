#!/usr/bin/env python3
"""probe: one read-only screen with the robot, its tasks, next fire times, last sends and log ages.

Usage:  python src/probe.py [--json] [--all] [--raw] [--brief] [--audit] [--live] [--width N] [--fixture FILE] [--history-fixture FILE]
   or:  python src/dreame_sched.py probe [--json] [--all] [--raw] [--fixture FILE]

--all adds every robot attribute, grouped by category (text), or as all_attributes (json).
--all masks Wi-Fi and network details (ap ssid, bssid, ip; keys mac; IPv4-looking strings). --raw shows them.
--brief prints one status line. --audit prints only the gaps between the raw state and the probe, or "audit ok".
--width N cuts every text line to N chars (default 200; JSON is not cut).

Reads through doradeck_web (Home Assistant GET only, or a saved fixture, or the last cache). A cache
read under 30 s old is used with no HTTP call; otherwise one GET refreshes data/cache/state.json. --live
forces that one GET. The cleaning history is the sensor sensor.<vacuum object id>_cleaning_history: one more
GET, cached the same way in data/cache/history.json. --history-fixture FILE reads it from a saved file instead.
Never writes to the robot or to Home Assistant. The only files it writes are the two caches.
Exit 0 when online, offline or with no data; exit 1 only when an explicit --fixture file cannot be read.
"""
import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import atomic_io  # noqa: E402
import dreame_sched as ds  # noqa: E402
import doradeck_web as web  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
# Fields the Home Assistant integration does not give us. Shown as not exposed, never guessed.
# (label, key in robot_settings or None when no key can ever carry it)
NOT_EXPOSED = (("firmware", "firmware_version"), ("time zone", "timezone"))
HISTORY_RUNS = 5  # the newest cleaning runs shown
SUMMARY_KEYS = ("cleaning_time", "cleaned_area", "startup_method", "cleaning_count", "total_cleaned_area",
                "total_cleaning_time")  # vacuum attributes for "Last run summary"; a missing one is skipped

TIME_RE = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
SENT_RE = re.compile(r"\| sent=([^|]*)")
TASK_ID_RE = re.compile(r"(\d+)-[0-3]-\d{1,2}:\d{2}-")
LOG_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}):\d{2} ")

# --all: every robot attribute, in this order. Anything not matched lands in OTHER, so none is dropped.
ATTR_ACTIVITY = ("running", "started", "paused", "returning", "cruising", "segment_cleaning", "zone_cleaning",
                 "spot_cleaning", "mapping", "cleaning_progress", "cleaning_time", "cleaned_area", "task_type",
                 "vacuum_state")
ATTR_ALERTS = ("has_error", "faults", "relocation_status", "low_water_warning", "dust_bag_status", "auto_empty_status")
ATTR_SCHEDULE = ("scheduled_clean", "dnd", "schedule")
ATTR_MAPS = ("maps", "map_count", "has_saved_map")
ATTR_CATEGORIES = ("ACTIVITY", "ALERTS", "CONSUMABLES AND STATS", "SCHEDULE-RELATED", "MAPS", "LISTS",
                   "TIMESTAMPS", "CONFIG", "OTHER")
ATTR_LIST_LIMIT = 200
MASK_KEYS = ("ssid", "bssid", "ip", "mac")  # --all hides these keys unless --raw
HIDDEN = "hidden"
IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


def attr_category(key, value):
    """The --all section a robot attribute belongs to. Explicit names first, then name patterns, then type."""
    if key in ATTR_ACTIVITY:
        return "ACTIVITY"
    if key in ATTR_ALERTS:
        return "ALERTS"
    if key.endswith("_left") or key.startswith("total_") or key == "cleaning_count":
        return "CONSUMABLES AND STATS"
    if key in ATTR_SCHEDULE or key.startswith("off_peak_"):
        return "SCHEDULE-RELATED"
    if key in ATTR_MAPS or key.startswith("selected_map"):
        return "MAPS"
    if key == "last_updated_time":
        return "TIMESTAMPS"
    if key == "capabilities" or key.endswith("_list"):
        return "LISTS"
    if isinstance(value, (dict, list)):
        return "OTHER"
    return "CONFIG"


def _compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _age_of(value, now):
    """'<value> (<age> ago)' for an epoch number or an ISO time; anything else is shown as it is."""
    if isinstance(value, bool):
        return _compact(value)
    try:
        if isinstance(value, (int, float)):
            ts = float(value)
        elif isinstance(value, str):
            ts = datetime.fromisoformat(value).timestamp()
        else:
            return _compact(value)
        return f"{_compact(value)} ({age_text(now.timestamp() - ts)} ago)"
    except (ValueError, OverflowError, OSError):
        return _compact(value)


def attr_value_text(key, value, schedule_chars, now):
    """One attribute as text: scalars as JSON, lists and dicts compact and cut at ATTR_LIST_LIMIT."""
    if key == "schedule":
        return f"decoded above, {schedule_chars} chars"
    if key == "last_updated_time" and isinstance(value, dict):
        return "{" + ", ".join(f"{k}: {_age_of(v, now)}" for k, v in value.items()) + "}"
    if attr_category(key, value) == "MAPS" and isinstance(value, (dict, list)):
        return f"{len(value)} entries"
    full = _compact(value)
    if len(full) > ATTR_LIST_LIMIT:
        return f"{full[:ATTR_LIST_LIMIT]}... (full length {len(full)})"
    return full


def _attach_all(model, state, want):
    """With --all, add the raw attributes (schedule left out: it is decoded above) and its length."""
    if not want:
        return model
    attrs = (state or {}).get("attributes") or {}
    model["all_attributes"] = {k: v for k, v in attrs.items() if k != "schedule"}
    if "schedule" in attrs:
        raw = attrs["schedule"]
        model["schedule_chars"] = len(raw) if isinstance(raw, str) else len(_compact(raw))
    return model


def mask_value(value):
    """A copy of an --all value with network details hidden: keys in MASK_KEYS and IPv4-looking strings become 'hidden'."""
    if isinstance(value, dict):
        return {k: HIDDEN if k in MASK_KEYS else mask_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [mask_value(v) for v in value]
    if isinstance(value, str) and IPV4_RE.search(value):
        return HIDDEN
    return value


def ap_signal_text(ap):
    """The --all text for the Wi-Fi attribute ap when masked: its signal only."""
    return f"rssi={_compact(ap.get('rssi'))} (ssid, bssid, ip hidden)"


def _all_lines(m, raw=False):
    """The --all text section: one key=value line per attribute, under its category. Masked unless raw."""
    attrs = m.get("all_attributes") or {}
    if not attrs and m.get("schedule_chars") is None:
        return ["all attributes: none in the state read"]
    now = datetime.fromisoformat(m["generated_at"])
    items = list((attrs if raw else mask_value(attrs)).items())
    if m.get("schedule_chars") is not None:
        items.append(("schedule", None))
    groups = {c: [] for c in ATTR_CATEGORIES}
    for key, value in items:
        category = attr_category(key, value)
        if key == "ap" and not raw and isinstance(value, dict):
            groups[category].append(f"    ap: {ap_signal_text(value)}")
        else:
            groups[category].append(f"    {key}={attr_value_text(key, value, m.get('schedule_chars'), now)}")
    lines = [f"all attributes ({len(items)}), grouped by category:"]
    for category in ATTR_CATEGORIES:
        if groups[category]:
            lines.append(category)
            lines.extend(groups[category])
    return lines


def local_time_exists(candidate):
    """False when the OS clock has no such local wall time (the spring-forward gap). Round trip: naive -> epoch -> local.

    A time that exists maps back to itself. A gap time maps to an hour or more later, so the fields differ.
    """
    try:
        back = time.localtime(time.mktime((candidate.year, candidate.month, candidate.day, candidate.hour,
                                           candidate.minute, candidate.second, 0, 0, -1)))
    except (OverflowError, OSError, ValueError):
        return True  # out of the clock's range: keep the old behaviour, do not guess
    return (back.tm_year, back.tm_mon, back.tm_mday, back.tm_hour, back.tm_min) == (
        candidate.year, candidate.month, candidate.day, candidate.hour, candidate.minute)


def next_fire(task, now):
    """Next datetime strictly after `now` when an enabled task with days runs, or None.

    `task` has "time" (HH:MM), "days" (names from ds.DAY_NAMES, e.g. "Tue"), "enabled" and "invalid".
    Times are naive local time, the same clock as `now`. A time equal to `now` counts as passed.
    A candidate the clock change removes (local_time_exists is False) is skipped; the next scheduled day is taken.
    """
    if not task.get("enabled") or task.get("invalid"):
        return None
    days = task.get("days") or []
    m = TIME_RE.fullmatch(str(task.get("time", "")))
    if not days or not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    for offset in range(15):  # today through the same weekday two weeks on, so a skipped weekly slot is still found
        day = now.date() + timedelta(days=offset)
        if ds.DAY_NAMES[day.isoweekday() % 7] not in days:  # isoweekday Sunday = 7, DAY_NAMES starts on Sunday
            continue
        candidate = datetime(day.year, day.month, day.day, hh, mm)
        if candidate > now and local_time_exists(candidate):
            return candidate
    return None


def missed_run(tasks, runs, now, grace=timedelta(minutes=30)):
    """"YYYY-MM-DD HH:MM" of the latest due task when the history holds no run since, else None.

    A hit means the run failed on the robot, or Home Assistant stopped receiving data."""
    if not runs:
        return None
    since = now - grace - timedelta(days=7)
    due = []
    for t in tasks:
        fire = next_fire(t, since)
        while fire and fire <= now - grace:
            due.append(fire)
            fire = next_fire(t, fire)
    if not due:
        return None
    latest = max(due)
    newest = max(r["start"] for r in runs)
    if newest >= (latest - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M"):
        return None
    return latest.strftime("%Y-%m-%d %H:%M")


def last_sends(path):
    """{task id: "YYYY-MM-DD HH:MM"} of the latest send that wrote the task, from send-log.log. Missing or garbled lines are skipped."""
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    out = {}
    for line in lines:
        ts = LOG_TS_RE.match(line)
        sent = SENT_RE.search(line)
        if not ts or not sent:
            continue
        for tid in TASK_ID_RE.findall(sent.group(1)):
            tid = int(tid)
            if ts.group(1) > out.get(tid, ""):
                out[tid] = ts.group(1)
    return out


def age_text(seconds):
    """'45m' under an hour, then '3h12m'. A file dated in the future shows 0m."""
    minutes = max(0, int(seconds)) // 60
    if minutes < 60:
        return f"{minutes}m"
    return f"{minutes // 60}h{minutes % 60:02d}m"


def log_ages(data_dir, now):
    """{'logs/name' or 'cache/name': age} for every file in data/logs and data/cache. Missing folders are skipped."""
    out = {}
    base = Path(data_dir)
    for sub in ("logs", "cache"):
        try:
            files = sorted(p for p in (base / sub).iterdir() if p.is_file())
        except OSError:
            continue
        for p in files:
            try:
                mtime = p.stat().st_mtime
            except OSError:
                continue
            out[f"{sub}/{p.name}"] = age_text(now.timestamp() - mtime)
    return out


CACHE_WINDOW_S = 30  # a default read reuses the cache file for this many seconds
STATE_CACHE = "state.json"
HISTORY_CACHE = "history.json"
HISTORY_404_CACHE = "history_404.json"  # marker: the history sensor answered 404 (kept apart so history.json is never fake)


def read_cache(cache_dir, name=STATE_CACHE):
    """(state, saved_at) from data/cache/<name>, or None when the file is missing or garbled."""
    try:
        d = json.loads((Path(cache_dir) / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(d, dict) and isinstance(d.get("state"), dict):
        return d["state"], str(d.get("saved_at", ""))
    return None


def cache_is_fresh(cache_dir, now, name=STATE_CACHE):
    """True when the cache file was written 0 to CACHE_WINDOW_S seconds before `now`. A future date is not fresh."""
    try:
        mtime = (Path(cache_dir) / name).stat().st_mtime
    except OSError:
        return False
    return 0 <= now.timestamp() - mtime < CACHE_WINDOW_S


def write_cache(cache_dir, state, now, name=STATE_CACHE):
    """Replace data/cache/<name> whole (temp file, then rename). A write failure is ignored: the screen still shows the read."""
    path = Path(cache_dir) / name
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_io.atomic_write(path, json.dumps({"saved_at": now.isoformat(timespec="seconds"), "state": state},
                                                ensure_ascii=False))
    except OSError:
        pass


def history_entity_id(entity):
    """The cleaning history sensor of a vacuum: vacuum.<object_id> -> sensor.<object_id>_cleaning_history."""
    return "sensor." + entity.partition(".")[2] + "_cleaning_history"


def history_runs(hist_state):
    """The newest HISTORY_RUNS runs, newest first. Each value is {timestamp (epoch), cleaning_time, cleaned_area, status?}.
    An entry with no numeric timestamp is skipped. start is local time, "YYYY-MM-DD HH:MM"."""
    attrs = (hist_state or {}).get("attributes") or {}
    runs = []
    for value in attrs.values():
        ts = value.get("timestamp") if isinstance(value, dict) else None
        if not isinstance(ts, (int, float)) or isinstance(ts, bool):
            continue
        try:
            start = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
        except (ValueError, OverflowError, OSError):
            continue
        run = {"timestamp": ts, "start": start, "duration": value.get("cleaning_time"),
               "area": value.get("cleaned_area")}
        if "status" in value:
            run["status"] = value["status"]
        runs.append(run)
    runs.sort(key=lambda r: r["timestamp"], reverse=True)
    return runs[:HISTORY_RUNS]


def _leading_number(text):
    """12 from "12 min" or "13 m²"; a plain number passes; anything else is None."""
    if isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        return float(text)
    m = re.match(r"\s*(\d+(?:\.\d+)?)", text) if isinstance(text, str) else None
    return float(m.group(1)) if m else None


def _run_kind(status):
    """The sensor has no Global/Selected flag; its status text is the closest signal: Cleaning = whole home, Room cleaning = chosen rooms."""
    return {"cleaning": "Whole home", "room cleaning": "Selected rooms"}.get(str(status).strip().lower())


def _blocked(value):
    """blocked_rooms is {room id: reason}; a list of 'Room N: reason' strings, empty when none."""
    if not isinstance(value, dict):
        return []
    return [f"Room {k}: {v}" for k, v in value.items()]


def history_view(hist_state):
    """The Cleaning History page's data: every run the sensor holds, newest first, plus totals (the Dreame app's header).

    A run is ok=False only when the sensor says so (completed is false); a run that
    says nothing counts as done. area_m2 and minutes are numbers or None. The sensor keeps no Global vs Selected Area
    flag, so none is shown."""
    attrs = (hist_state or {}).get("attributes") or {}
    runs = []
    for value in attrs.values():
        ts = value.get("timestamp") if isinstance(value, dict) else None
        if not isinstance(ts, (int, float)) or isinstance(ts, bool):
            continue
        try:
            start = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
        except (ValueError, OverflowError, OSError):
            continue
        status = value.get("status")
        ok = value.get("completed") is not False  # "status" is the task type (Room cleaning), not the outcome
        runs.append({"timestamp": ts, "start": start, "area_m2": _leading_number(value.get("cleaned_area")),
                     "minutes": _leading_number(value.get("cleaning_time")), "ok": ok, "status": status,
                     "suction": value.get("suction_level"), "water": value.get("water_volume"),
                     "kind": _run_kind(status), "reason": value.get("interrupt_reason"),
                     "blocked": _blocked(value.get("blocked_rooms")), "end": value.get("multiple_cleaning_time")})
    runs.sort(key=lambda r: r["timestamp"], reverse=True)
    totals = {"area_m2": round(sum(r["area_m2"] or 0 for r in runs)), "minutes": round(sum(r["minutes"] or 0 for r in runs)),
              "cycles": len(runs)}
    return {"runs": runs, "totals": totals}


def run_summary(attrs):
    """The SUMMARY_KEYS the vacuum state has; a missing or null one is left out."""
    return {k: attrs[k] for k in SUMMARY_KEYS if attrs.get(k) is not None}


def fetch_history(settings, vacuum_entity):
    """(state, status, reason): one GET of the history sensor. status is "ok", "not found" (404) or "error"."""
    try:
        return ds.ha_get("/api/states/" + history_entity_id(vacuum_entity), settings), "ok", None
    except urllib.error.HTTPError as e:
        return None, ("not found" if e.code == 404 else "error"), f"HTTP {e.code}"
    except (OSError, ValueError) as e:
        return None, "error", type(e).__name__


def read_history(settings, fixture, history_fixture, cache_dir, now, live, vacuum_failed):
    """(state, status, reason) for the history sensor. Fixture mode reads only history_fixture (none means absent).
    Live mode uses data/cache/history.json inside the 30 s window, else one GET. A 404 is cached as a marker in
    history_404.json for the same window; --live skips it. An error is never cached. When the vacuum read itself failed,
    no GET is spent: the cached history is used, or the read is shown as failed."""
    if fixture:
        if not history_fixture:
            return None, "not found", None
        try:
            return json.loads(Path(history_fixture).read_text(encoding="utf-8")), "ok", None
        except (OSError, ValueError):
            return None, "error", "history fixture unreadable"
    if not live and cache_is_fresh(cache_dir, now, HISTORY_CACHE):
        cached = read_cache(cache_dir, HISTORY_CACHE)
        if cached:
            return cached[0], "ok", None
    if not live and cache_is_fresh(cache_dir, now, HISTORY_404_CACHE):
        return None, "not found", None
    if vacuum_failed:
        cached = read_cache(cache_dir, HISTORY_CACHE)
        return (cached[0], "ok", None) if cached else (None, "error", "Home Assistant not reached")
    state, status, reason = fetch_history(settings, settings["entity"])
    if state is not None:
        write_cache(cache_dir, state, now, HISTORY_CACHE)
        try:
            (Path(cache_dir) / HISTORY_404_CACHE).unlink()
        except OSError:
            pass  # no marker to drop
    elif status == "not found":
        write_cache(cache_dir, {"not_found": True}, now, HISTORY_404_CACHE)
    return state, status, reason


def _model(status, now, **fields):
    base = {"status": status, "ok": status == "ok", "offline": True, "source": None, "reason": None,
            "cache_saved_at": None, "generated_at": now.isoformat(timespec="seconds"), "robot": None,
            "robot_settings": {}, "tasks": [], "next_fire": {}, "not_exposed": [], "log_ages": {},
            "last_runs": [], "last_run_summary": {}, "history_entity": None, "history_status": None,
            "history_reason": None, "build": web.BUILD}
    base.update(fields)
    return base


def collect(settings, fixture=None, cache_dir=None, data_dir=None, now=None, all_attrs=False, raw_out=None,
            live=False, history_fixture=None):
    """Gather everything the screen shows. Source order: --fixture file, then a fresh cache, then one live GET, then the cache.

    live=True skips the fresh-cache step. all_attrs=True also adds every raw robot attribute (see _attach_all).
    raw_out, a dict, receives the raw state under "state" (for --audit). history_fixture, a file, stands in for the
    cleaning history sensor (absent when None).
    """
    now = now or datetime.now()
    cache_dir = Path(cache_dir) if cache_dir is not None else CACHE_DIR
    data_dir = Path(data_dir) if data_dir is not None else DATA_DIR
    reason, source, state, saved_at = None, None, None, None
    if fixture:
        try:
            state, source = web.load_raw_state(settings, fixture), "fixture"
        except web.SourceError as e:
            return _attach_all(_model("error", now, reason=str(e), log_ages=log_ages(data_dir, now)), None, all_attrs)
    else:
        if not live and cache_is_fresh(cache_dir, now):
            cached = read_cache(cache_dir)
            if cached:
                state, saved_at = cached
                source = "cache"
        if state is None:
            try:
                state, source = web.load_raw_state(settings), "live"
                write_cache(cache_dir, state, now)
            except web.SourceError as e:
                reason = str(e)
                cached = read_cache(cache_dir)
                if cached:
                    state, saved_at = cached
                    source = "cache"
    ages = log_ages(data_dir, now)
    if raw_out is not None:
        raw_out["state"] = state
    if state is None:
        return _attach_all(_model("no data", now, reason=reason or "no cache file", log_ages=ages), None, all_attrs)

    payload = web.build_payload(state, settings["entity"], source)
    last = last_sends(data_dir / "logs" / "send-log.log")
    tasks, fires = [], {}
    for t in payload["tasks"]:
        fire = next_fire(t, now)
        fires[str(t["id"])] = fire.isoformat(timespec="seconds") if fire else None
        tasks.append({
            "id": t["id"], "time": t["time"], "days": t["days"], "enabled": t["enabled"],
            "invalid": t["invalid"], "once": t["once"], "global": t["global"], "decode_error": t["decode_error"],
            "rooms": [{"id": r["id"], "name": r["name"], "suction": r["suction"], "cycles": r["cycles"]}
                      for r in t["rooms"]],
            "next_fire": fires[str(t["id"])], "last_send": last.get(t["id"]),
        })
    settings_seen = payload["robot_settings"]
    hist_state, hist_status, hist_reason = read_history(settings, fixture, history_fixture, cache_dir, now, live,
                                                        vacuum_failed=reason is not None)
    model = _model("ok", now, offline=True if (source == "cache" and reason) else bool(payload["offline"]), source=source,
                   reason=reason, cache_saved_at=saved_at, robot=payload["robot"], robot_settings=settings_seen,
                   tasks=tasks, next_fire=fires,
                   not_exposed=[label for label, key in NOT_EXPOSED if key not in settings_seen],
                   log_ages=ages, last_runs=history_runs(hist_state) if hist_status == "ok" else [],
                   last_run_summary=run_summary((state or {}).get("attributes") or {}),
                   history_entity=history_entity_id(settings["entity"]), history_status=hist_status,
                   history_reason=hist_reason)
    return _attach_all(model, state, all_attrs)


def _room_text(r):
    return f"{r['name']} s{r['suction']} c{r['cycles']}"


def _log_lines(m):
    items = [f"{name} {age}" for name, age in m["log_ages"].items()]
    if not items:
        return ["logs and cache: no files (folder missing or empty)"]
    rows = ["logs and cache (age since last write):"]
    for i in range(0, len(items), 3):
        rows.append("  " + " | ".join(items[i:i + 3]))
    return rows


def render_text(m, raw=False):
    build = m.get("build") or {}
    head = f"DoraDeck probe {m['generated_at'].replace('T', ' ')} | build {build.get('sha')} {build.get('date')}"
    if build.get("dirty"):
        head += " (uncommitted changes)"
    lines = [head]
    if m["status"] != "ok":
        lines.append("no data" if m["status"] == "no data" else "error")
        lines.append(f"reason: {m['reason']}")
        return "\n".join(lines + _log_lines(m) + _all_section(m, raw))
    link = "OFFLINE" if m["offline"] else "ONLINE"
    src = f"source {m['source']}"
    if m["source"] == "cache":
        src += f" (saved {m['cache_saved_at']})"
    lines.append(f"robot {link} | {src}")
    if m["reason"]:
        lines.append(f"live read failed: {m['reason']}")
    r = m["robot"]
    battery = "not reported" if r["battery"] is None else f"{r['battery']}%"
    lines.append(f"name {r['name']} | state {r['state']} | battery {battery} | map {r['selected_map']}")
    if m["robot_settings"]:
        pairs = ", ".join(f"{k}={v}" for k, v in m["robot_settings"].items())
        lines.append(f"settings present ({len(m['robot_settings'])}): {pairs}")
    else:
        lines.append("settings present: none")
    for label in m["not_exposed"]:
        lines.append(f"{label}: not exposed by the integration")
    lines.extend(_history_lines(m))
    missed = missed_run(m["tasks"], m["last_runs"], datetime.fromisoformat(m["generated_at"]))
    if missed:
        lines.append(f"WARNING: no run logged for the {missed} task (robot error, or Home Assistant data is stale)")
    lines.append(f"tasks ({len(m['tasks'])}); s = suction code, c = cycles, per room")
    lines.append("  id  time   days                     state    next fire         last send         rooms")
    for t in m["tasks"]:
        days = " ".join(t["days"]) or "no days"
        state = "invalid" if t["invalid"] else ("on" if t["enabled"] else "off")
        if t["decode_error"]:
            rooms = "undecodable"
        elif t["global"]:
            rooms = "global (all rooms)"
        else:
            rooms = ", ".join(_room_text(x) for x in t["rooms"]) or "no rooms"
        fire = datetime.fromisoformat(t["next_fire"]).strftime("%a %d %b %H:%M") if t["next_fire"] else "-"
        sent = t["last_send"] or "never logged"
        lines.append(f"{t['id']:>4}  {t['time']:<5}  {days:<23}  {state:<7}  {fire:<16}  {sent:<16}  {rooms}")
    return "\n".join(lines + _log_lines(m) + _all_section(m, raw))


def _history_lines(m):
    """The cleaning history: the newest runs, or the sensor id tried when it is absent; then the vacuum's run summary."""
    status = m.get("history_status")
    if status == "not found":
        lines = [f"Cleaning History: sensor not found ({m['history_entity']})"]
    elif status == "error":
        lines = [f"Cleaning History: read failed ({m['history_reason']})"]
    elif m["last_runs"]:
        lines = [f"Last runs (newest first, up to {HISTORY_RUNS}); duration, area, status when logged:"]
        for run in m["last_runs"]:
            status_text = f"  {run['status']}" if "status" in run else ""
            lines.append(f"  {run['start']}  {run['duration'] or '-':<8}  {run['area'] or '-':<6}{status_text}".rstrip())
    else:
        lines = ["Last runs: none in the cleaning history sensor"]
    summary = m["last_run_summary"]
    if summary:
        lines.append("Last run summary: " + ", ".join(f"{k}={v}" for k, v in summary.items()))
    else:
        lines.append("Last run summary: none in the state read")
    return lines


def _all_section(m, raw):
    """[] unless --all was asked for; then a blank line and the attribute section."""
    if "all_attributes" not in m:
        return []
    return [""] + _all_lines(m, raw)


def audit_gaps(state, model):
    """Every place the probe model disagrees with the raw state. [] means the probe shows all of it."""
    attrs = (state or {}).get("attributes") or {}
    shown = model.get("all_attributes") or {}
    gaps = []
    for key in attrs:
        if key != "schedule" and key not in shown:
            gaps.append(f"attribute missing from probe output: {key}")
    probe_tasks = {t["id"]: t for t in model["tasks"]}
    for raw in ds.tasks_from_attribute(attrs.get("schedule")):
        p = probe_tasks.get(raw["id"])
        if p is None:
            gaps.append(f"task {raw['id']} missing from probe tasks")
            continue
        days = ds.repeats_to_days(raw["repeats"])
        if (p["time"], p["enabled"], p["days"]) != (raw["time"], raw["enabled"], days):
            gaps.append(f"task {raw['id']} differs from the raw schedule (time, enabled or days)")
    rooms = attrs.get("rooms") or {}
    want = {int(r["id"]): r["name"] for r in rooms.get(attrs.get("selected_map")) or []}
    for t in model["tasks"]:
        for r in t["rooms"]:
            if r["id"] in want and r["name"] != want[r["id"]]:
                gaps.append(f"task {t['id']} room {r['id']} is named '{r['name']}', selected map says "
                            f"'{want[r['id']]}'")
    return gaps


def render_brief(m):
    """One status line: link, state, battery, task count and the next fire."""
    if m["status"] != "ok":
        return f"robot {m['status']} | reason: {m['reason']}"
    r = m["robot"]
    link = "OFFLINE" if m["offline"] else "ONLINE"
    battery = "not reported" if r["battery"] is None else f"{r['battery']}%"
    fires = sorted(v for v in m["next_fire"].values() if v)
    nxt = datetime.fromisoformat(fires[0]).strftime("%a %d %b %H:%M") if fires else "none"
    return f"robot {link} | state {r['state']} | battery {battery} | tasks {len(m['tasks'])} | next fire {nxt}"


def fit_width(text, width):
    """Every line cut to `width` characters."""
    return "\n".join(line[:width] for line in text.splitlines())


def main(argv=None):
    p = argparse.ArgumentParser(prog="probe", description="Read-only view of the robot, tasks and logs.")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--all", action="store_true", help="also show every robot attribute (read-only)")
    p.add_argument("--raw", action="store_true", help="with --all, show Wi-Fi and network details unmasked")
    p.add_argument("--live", action="store_true", help="always read Home Assistant once (skip the 30 s cache)")
    p.add_argument("--brief", action="store_true", help="one status line")
    p.add_argument("--audit", action="store_true", help="print only gaps against the raw state; exit 1 if any")
    p.add_argument("--width", type=int, default=200, metavar="N", help="cut every text line to N chars (default 200)")
    p.add_argument("--fixture", metavar="FILE", help="saved state file instead of Home Assistant")
    p.add_argument("--history-fixture", metavar="FILE", help="saved cleaning history sensor file instead of Home Assistant")
    args = p.parse_args(sys.argv[1:] if argv is None else argv)
    if args.width < 1:
        p.error("--width must be at least 1")
    raw = {}
    model = collect(ds.load_settings(), fixture=args.fixture, all_attrs=args.all or args.audit, raw_out=raw,
                    live=args.live, history_fixture=args.history_fixture)
    if args.audit:
        if model["status"] != "ok":
            gaps = [f"no state to audit: {model['reason'] or model['status']}"]
        else:
            gaps = audit_gaps(raw.get("state"), model)
        print(fit_width("\n".join(gaps) if gaps else "audit ok", args.width))
        return 1 if gaps else 0
    if args.json:
        if "all_attributes" in model and not args.raw:
            model = dict(model, all_attributes=mask_value(model["all_attributes"]))
        print(json.dumps(model, indent=2, default=str))
    else:
        print(fit_width(render_brief(model) if args.brief else render_text(model, args.raw), args.width))
    return 1 if model["status"] == "error" else 0


if __name__ == "__main__":
    sys.exit(main())


def activity_path(entity, start_iso):
    """The one Home Assistant history GET for the Overview tab: the vacuum's state changes since start_iso, no attributes."""
    return ("/api/history/period/" + urllib.parse.quote(start_iso, safe="") + "?filter_entity_id="
            + urllib.parse.quote(entity, safe="._") + "&minimal_response&no_attributes")


def activity_view(raw, now_iso):
    """Pure: HA history rows -> {"events": newest first [{state, at}], "segments": oldest first [{state, from, to}]}.
    Repeats of the same state are merged; rows without a state or a time are skipped."""
    rows = raw[0] if isinstance(raw, list) and raw and isinstance(raw[0], list) else []
    seq = []
    for r in rows:
        if not isinstance(r, dict) or not isinstance(r.get("state"), str):
            continue
        at = r.get("last_changed") or r.get("last_updated")
        if not isinstance(at, str):
            continue
        if seq and seq[-1]["state"] == r["state"]:
            continue
        seq.append({"state": r["state"], "at": at})
    segs = [{"state": e["state"], "from": e["at"], "to": seq[i + 1]["at"] if i + 1 < len(seq) else now_iso}
            for i, e in enumerate(seq)]
    return {"events": list(reversed(seq)), "segments": segs}
