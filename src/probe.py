#!/usr/bin/env python3
"""probe: one read-only screen with the robot, its tasks, next fire times, last sends and log ages.

Usage:  python src/probe.py [--json] [--fixture FILE]
   or:  python src/dreame_sched.py probe [--json] [--fixture FILE]

Reads through doradeck_web (Home Assistant GET only, or a saved fixture, or the last cache). Never writes
anything: not the robot, not Home Assistant, not the cache. Exit 0 when online, offline or with no data;
exit 1 only when an explicit --fixture file cannot be read.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dreame_sched as ds  # noqa: E402
import doradeck_web as web  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
# Fields the Home Assistant integration does not give us. Shown as not exposed, never guessed.
# (label, key in robot_settings or None when no key can ever carry it)
NOT_EXPOSED = (("firmware", "firmware_version"), ("time zone", "timezone"), ("Cleaning History", None))

TIME_RE = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
SENT_RE = re.compile(r"\| sent=([^|]*)")
TASK_ID_RE = re.compile(r"(\d+)-[0-3]-\d{1,2}:\d{2}-")
LOG_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}):\d{2} ")


def next_fire(task, now):
    """Next datetime strictly after `now` when an enabled task with days runs, or None.

    `task` has "time" (HH:MM), "days" (names from ds.DAY_NAMES, e.g. "Tue"), "enabled" and "invalid".
    Times are naive local time, the same clock as `now`. A time equal to `now` counts as passed.
    """
    if not task.get("enabled") or task.get("invalid"):
        return None
    days = task.get("days") or []
    m = TIME_RE.fullmatch(str(task.get("time", "")))
    if not days or not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    for offset in range(8):  # today through the same weekday one week on
        day = now.date() + timedelta(days=offset)
        if ds.DAY_NAMES[day.isoweekday() % 7] not in days:  # isoweekday Sunday = 7, DAY_NAMES starts on Sunday
            continue
        candidate = datetime(day.year, day.month, day.day, hh, mm)
        if candidate > now:
            return candidate
    return None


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


def read_cache(cache_dir):
    """(state, saved_at) from data/cache/state.json, or None when the file is missing or garbled."""
    try:
        d = json.loads((Path(cache_dir) / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(d, dict) and isinstance(d.get("state"), dict):
        return d["state"], str(d.get("saved_at", ""))
    return None


def _model(status, now, **fields):
    base = {"status": status, "ok": status == "ok", "offline": True, "source": None, "reason": None,
            "cache_saved_at": None, "generated_at": now.isoformat(timespec="seconds"), "robot": None,
            "robot_settings": {}, "tasks": [], "next_fire": {}, "not_exposed": [], "log_ages": {},
            "build": web.BUILD}
    base.update(fields)
    return base


def collect(settings, fixture=None, cache_dir=None, data_dir=None, now=None):
    """Gather everything the screen shows. Source order: --fixture file, then live GET, then the cache."""
    now = now or datetime.now()
    cache_dir = Path(cache_dir) if cache_dir is not None else CACHE_DIR
    data_dir = Path(data_dir) if data_dir is not None else DATA_DIR
    reason, source, state, saved_at = None, None, None, None
    if fixture:
        try:
            state, source = web.load_raw_state(settings, fixture), "fixture"
        except web.SourceError as e:
            return _model("error", now, reason=str(e), log_ages=log_ages(data_dir, now))
    else:
        try:
            state, source = web.load_raw_state(settings), "live"
        except web.SourceError as e:
            reason = str(e)
            cached = read_cache(cache_dir)
            if cached:
                state, saved_at = cached
                source = "cache"
    ages = log_ages(data_dir, now)
    if state is None:
        return _model("no data", now, reason=reason or "no cache file", log_ages=ages)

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
    return _model("ok", now, offline=True if source == "cache" else bool(payload["offline"]), source=source,
                  reason=reason, cache_saved_at=saved_at, robot=payload["robot"], robot_settings=settings_seen,
                  tasks=tasks, next_fire=fires,
                  not_exposed=[label for label, key in NOT_EXPOSED if key is None or key not in settings_seen],
                  log_ages=ages)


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


def render_text(m):
    build = m.get("build") or {}
    head = f"DoraDeck probe {m['generated_at'].replace('T', ' ')} | build {build.get('sha')} {build.get('date')}"
    if build.get("dirty"):
        head += " (uncommitted changes)"
    lines = [head]
    if m["status"] != "ok":
        lines.append("no data" if m["status"] == "no data" else "error")
        lines.append(f"reason: {m['reason']}")
        return "\n".join(lines + _log_lines(m))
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
    return "\n".join(lines + _log_lines(m))


def main(argv=None):
    p = argparse.ArgumentParser(prog="probe", description="Read-only view of the robot, tasks and logs.")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--fixture", metavar="FILE", help="saved state file instead of Home Assistant")
    args = p.parse_args(sys.argv[1:] if argv is None else argv)
    model = collect(ds.load_settings(), fixture=args.fixture)
    print(json.dumps(model, indent=2, default=str) if args.json else render_text(model))
    return 1 if model["status"] == "error" else 0


if __name__ == "__main__":
    sys.exit(main())
