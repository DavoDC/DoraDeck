#!/usr/bin/env python3
"""dreame_sched: read-only CLI MVP for a Dreame L40 Plus robot's on-robot schedules.

Commands (no command ever writes to the robot):
  parse "<raw schedule string>"   decode the string Tasshack reads from siid 8 piid 2
  read                            fetch the vacuum entity from local Home Assistant, print any schedule attributes
  check "<raw>"                   compare decoded tasks to the plan in cleaning-schedule.md (times only)

Format source: Tasshack/dreame-vacuum device.py _schedule_changed (MIT):
  tasks joined by ';', each  id-state-time-repeats-once-map_id-suction-water-options
  state 1/2 enabled, 3 invalid; repeats = 7 digits; options = comma list or 0.
UNKNOWN (decode from a real string, then record in webapp-build-plan.md):
  the weekday order of `repeats`, and the room encoding inside `options`.

HA access: config/config.json (keys ha_url, ha_token, entity_id) relative to the repo root.
Env vars DORA_HA_URL, DORA_HA_TOKEN, DORA_HA_ENTITY override the file.
The token is never printed.
"""
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

PLAN_TIME = "13:00"
REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "config" / "config.json"
DEFAULTS = {"url": "http://localhost:8123", "token": None, "entity": "vacuum.dora_l40"}


def load_settings(path=CONFIG_PATH):
    """Settings from the JSON config file, with DORA_HA_* env vars taking precedence."""
    s = dict(DEFAULTS)
    p = Path(path)
    if p.exists():
        data = json.loads(p.read_text(encoding="utf-8"))
        s["url"] = data.get("ha_url", s["url"])
        s["token"] = data.get("ha_token", s["token"])
        s["entity"] = data.get("entity_id", s["entity"])
    s["url"] = os.environ.get("DORA_HA_URL", s["url"])
    s["token"] = os.environ.get("DORA_HA_TOKEN", s["token"])
    s["entity"] = os.environ.get("DORA_HA_ENTITY", s["entity"])
    return s


def parse_schedule(raw):
    """Return a list of task dicts; ignores malformed pieces like the integration does."""
    tasks = []
    for piece in (raw or "").split(";"):
        if "-" not in piece:
            continue
        p = piece.split("-")
        if len(p) < 9:
            continue
        tasks.append({
            "id": int(p[0]),
            "enabled": p[1] in ("1", "2"),
            "invalid": p[1] == "3",
            "time": p[2],
            "repeats": p[3].zfill(7),
            "once": p[4] == "0",
            "map_id": p[5],
            "suction": int(p[6]),
            "water": int(p[7]),
            "options": None if p[8] == "0" else p[8].split(","),
        })
    return tasks


def tasks_from_attribute(value):
    """Tasks from the HA `schedule` attribute. Live HA gives a list of dicts; the old CLI string also works."""
    if isinstance(value, str):
        return parse_schedule(value)
    tasks = []
    for item in value or []:
        if not isinstance(item, dict):
            continue
        opts = item.get("options")
        tasks.append({
            "id": int(item["id"]),
            "enabled": bool(item.get("enabled")),
            "invalid": bool(item.get("invalid")),
            "time": str(item.get("time", "")),
            "repeats": str(item.get("repeats", "")).zfill(7),
            "once": bool(item.get("once")),
            "map_id": str(item.get("map_id", "")),
            "suction": int(item.get("suction_level", 0)),
            "water": int(item.get("water_volume", 0)),
            "options": None if not opts else [str(o) for o in opts],
        })
    return tasks


def format_tasks(tasks):
    lines = ["id state    time  repeats(7)  once map suction water options"]
    for t in tasks:
        state = "invalid" if t["invalid"] else ("on" if t["enabled"] else "off")
        opts = ",".join(t["options"]) if t["options"] else "0"
        lines.append(f'{t["id"]:>2} {state:<7} {t["time"]:>5}  {t["repeats"]}  '
                     f'{int(t["once"]):>4} {t["map_id"]:>3} {t["suction"]:>7} {t["water"]:>5} {opts}')
    return "\n".join(lines)


def check_plan(tasks):
    """Time-only check against the plan: enabled tasks, all at the planned run time."""
    problems = []
    if not tasks:
        problems.append("no tasks on the robot")
    for t in tasks:
        if not t["enabled"]:
            problems.append(f'task {t["id"]} is disabled')
        if t["time"] != PLAN_TIME and t["options"] is not None:
            problems.append(f'task {t["id"]} runs at {t["time"]}, plan is {PLAN_TIME}')
        if t["options"] is None:
            problems.append(f'task {t["id"]} has options 0 (looks like Global cleaning, cleans every room)')
    return problems


DAY_NAMES = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")  # repeats mask is Sunday first


def repeats_to_days(mask):
    """7 char mask, index 0 = Sunday ... 6 = Saturday; '1' means the task runs that day."""
    if not isinstance(mask, str) or len(mask) != 7 or set(mask) - {"0", "1"}:
        raise ValueError(f"repeats mask must be 7 chars of 0/1, got {mask!r}")
    return [DAY_NAMES[i] for i, ch in enumerate(mask) if ch == "1"]


def decode_options(options, rooms):
    """Decode a task's options list. None means Global cleaning (all rooms).

    Each room option is an integer: low byte = room id, byte 2 = flags (0x11 constant, shown raw),
    byte 3 = number of rooms in the task, top byte 0x43. Names come from the HA `rooms` attribute
    shaped {"MapName": [{"id": 2, "name": "Kitchen"}, ...]}.
    """
    if options is None:
        return {"global": True, "rooms": [], "room_count": 0, "flags": None}
    names = {}
    for lst in (rooms or {}).values():
        for r in lst or []:
            names[int(r["id"])] = r["name"]
    room_list = []
    count = 0
    flags = None
    for opt in options:
        value = int(opt)
        room_id = value & 0xFF
        flags = hex((value >> 8) & 0xFF)
        count = (value >> 16) & 0xFF
        room_list.append({"id": room_id, "name": names.get(room_id, f"Room {room_id}")})
    return {"global": False, "rooms": room_list, "room_count": count, "flags": flags}


def ha_get(path, settings):
    token = settings["token"]
    if not token or token == "YOUR_LONG_LIVED_TOKEN_HERE":
        raise SystemExit("Set ha_token in config/config.json or DORA_HA_TOKEN "
                         "(create a long-lived token in HA: Profile > Security).")
    req = urllib.request.Request(settings["url"] + path, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def cmd_read():
    settings = load_settings()
    t0 = time.time()
    state = ha_get("/api/states/" + settings["entity"], settings)
    attrs = state.get("attributes", {})
    print(f"state={state.get('state')} ({time.time() - t0:.2f}s)")
    hits = {k: v for k, v in attrs.items() if "schedul" in k.lower()}
    if not hits:
        print("no attribute with 'schedul' in its name; attribute keys:", ", ".join(sorted(attrs)))
        return 1
    print(json.dumps(hits, indent=2, default=str))
    return 0


def main(argv):
    if len(argv) < 2 or argv[1] not in ("parse", "read", "check"):
        print(__doc__)
        return 2
    if argv[1] == "read":
        return cmd_read()
    if len(argv) < 3:
        print("give the raw schedule string in quotes")
        return 2
    tasks = parse_schedule(argv[2])
    if argv[1] == "parse":
        print(format_tasks(tasks))
        return 0
    problems = check_plan(tasks)
    print("\n".join(problems) if problems else "OK: matches the time plan")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
