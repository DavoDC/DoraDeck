"""Per-day record of what the weekly schedule held, so the History tab can name a run's rooms from the plan of THAT day.

The cleaning-history sensor keeps no room list for a run. The schedule does: a run that starts within a few minutes of a
task on its weekday is almost surely that task. The schedule changes over time, so every change is stored as a version
with its time; a run is matched against the version in force when it started."""
import json
from datetime import datetime

import atomic_io

FILE = "schedule_snapshots.json"
MAX_VERSIONS = 400  # shortcut: keep the newest 400 changes (years of normal editing), raise if a long archive is wanted
TOLERANCE_MIN = 5   # robot starts a task within a minute or two of its time
DAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")


def _slim(tasks):
    out = []
    for t in tasks or []:
        if not isinstance(t, dict) or t.get("invalid") or not t.get("enabled", True):
            continue
        out.append({"id": t.get("id"), "time": t.get("time"), "days": list(t.get("days") or []), "global": bool(t.get("global")),
                    "map_id": t.get("map_id"),
                    "rooms": [{"id": r.get("id"), "name": r.get("name")} for r in (t.get("rooms") or []) if isinstance(r, dict)]})
    out.sort(key=lambda x: (str(x["time"]), str(x["id"])))
    return out


def load(cache_dir):
    try:
        v = json.loads((cache_dir / FILE).read_text(encoding="utf-8")).get("versions")
        return v if isinstance(v, list) else []
    except (OSError, ValueError, AttributeError):
        return []


def record(cache_dir, tasks, now=None):
    """Append a version when the schedule differs from the newest stored one; True when written. An empty schedule is not stored."""
    now = now or datetime.now().astimezone()
    slim = _slim(tasks)
    if not slim:
        return False  # an unread or empty schedule is not a plan worth remembering
    versions = load(cache_dir)
    if versions and versions[-1].get("tasks") == slim:
        return False
    versions.append({"at": now.isoformat(timespec="seconds"), "tasks": slim})
    atomic_io.atomic_write(cache_dir / FILE, json.dumps({"versions": versions[-MAX_VERSIONS:]}, indent=1))
    return True


def guess_rooms(versions, start_ts):
    """The task a run most likely was: {"time", "rooms", "global", "basis"} or None. basis is "snapshot" when a stored
    version was in force at the start, "later" when only a newer version exists (best effort for runs from before the first snapshot)."""
    if not versions:
        return None
    start = datetime.fromtimestamp(start_ts).astimezone()
    basis, chosen = "later", versions[0]
    for v in versions:
        try:
            if datetime.fromisoformat(v["at"]).timestamp() <= start_ts:
                basis, chosen = "snapshot", v
        except (KeyError, ValueError, TypeError):
            continue
    day, mins = DAYS[(start.weekday() + 1) % 7], start.hour * 60 + start.minute
    best = None
    for t in chosen.get("tasks", []):
        try:
            h, m = str(t["time"]).split(":")[:2]
            gap = abs(int(h) * 60 + int(m) - mins)
        except (KeyError, ValueError):
            continue
        if day in t.get("days", []) and gap <= TOLERANCE_MIN and (best is None or gap < best[0]):
            best = (gap, t)
    if not best:
        return None
    t = best[1]
    return {"time": t["time"], "rooms": t["rooms"], "global": t["global"], "basis": basis}
