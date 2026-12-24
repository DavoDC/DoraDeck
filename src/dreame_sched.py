#!/usr/bin/env python3
"""dreame_sched: read-only CLI MVP for a Dreame L40 Plus robot's on-robot schedules.

Commands (no command ever writes to the robot):
  parse "<raw schedule string>"   decode the string Tasshack reads from siid 8 piid 2
  read                            fetch the vacuum entity from local Home Assistant, print any schedule attributes
  check "<raw>"                   compare decoded tasks to the plan in cleaning-schedule.md (times only)
  build                           DRY RUN: read room ids from HA, print the 7 planned task strings, send nothing
  probe [--json] [--fixture FILE] read-only one-screen view: robot, tasks, next fire, last sends, log ages (src/probe.py)

Format source: Tasshack/dreame-vacuum device.py _schedule_changed (MIT):
  tasks joined by ';', each  id-state-time-repeats-once-map_id-suction-water-options
  state 1/2 enabled, 3 invalid, anything else (0 inferred) off; repeats = 7 digits; options = comma list or 0.
Decoded (see docs/ScheduleFormat.md): repeats is Sunday first; options is one integer per room.

HA access: config/config.json (keys ha_url, ha_token, entity_id) relative to the repo root.
Env vars DORA_HA_URL, DORA_HA_TOKEN, DORA_HA_ENTITY override the file.
The token is never printed.
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

PLAN_TIME = "13:00"
EXTRA_TIME = "14:00"  # second task of the day: the other rooms, an hour after the daily base rooms
REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "config" / "config.json"
DEFAULTS = {"url": "http://localhost:8123", "token": None, "entity": "vacuum.dora_l40"}
CLEANING_MODE_NUMBERS = {"vacuum": 0, "mop": 1, "vacuum_and_mop": 2, "mop_after_vacuum": 3}  # the robot's cleaning_mode codes
DEFAULT_ALLOWED_MODES = ["vacuum"]  # safety default: vacuum only unless the owner lists more in config.json


def _allowed_modes(value):
    """A list of known mode names, else the vacuum-only default. Never raises."""
    if isinstance(value, list) and value and all(isinstance(m, str) and m in CLEANING_MODE_NUMBERS for m in value):
        return list(value)
    return list(DEFAULT_ALLOWED_MODES)


def load_settings(path=CONFIG_PATH):
    """Settings from the JSON config file, with DORA_HA_* env vars taking precedence."""
    s = dict(DEFAULTS)
    s["allowed_cleaning_modes"] = list(DEFAULT_ALLOWED_MODES)
    s["allow_writes"] = False  # nothing is sent to the robot unless the owner opts in
    p = Path(path)
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:  # one plain line and a fix, never a traceback
            raise SystemExit(f"{p.name} is not valid JSON (line {exc.lineno}): restore config.example.json over it, or delete it to use the defaults.")
        if not isinstance(data, dict):  # valid JSON of another shape (a list, a number) has no keys to read
            raise SystemExit(f"{p.name} must be a JSON object, got {type(data).__name__}: restore config.example.json over it, or delete it to use the defaults.")
        s["url"] = data.get("ha_url", s["url"])
        s["token"] = data.get("ha_token", s["token"])
        s["entity"] = data.get("entity_id", s["entity"])
        s["allowed_cleaning_modes"] = _allowed_modes(data.get("allowed_cleaning_modes"))
        s["allow_writes"] = data.get("allow_writes") is True  # only a real true, never "true" or 1
        if data.get("ha_device_id"):
            s["device_id"] = data["ha_device_id"]
    s["url"] = os.environ.get("DORA_HA_URL", s["url"]).rstrip("/").replace("//localhost", "//127.0.0.1", 1)  # "localhost" costs about 2 s per call on Windows (IPv6 tried first)
    s["token"] = os.environ.get("DORA_HA_TOKEN", s["token"])
    s["entity"] = os.environ.get("DORA_HA_ENTITY", s["entity"])
    return s


def device_url(settings):
    """Browser link to the robot's Home Assistant device page, or None when no device id is configured."""
    if not settings.get("device_id"):
        return None
    base = settings["url"].replace("//127.0.0.1", "//localhost", 1)
    return f'{base}/config/devices/device/{settings["device_id"]}'


def parse_schedule(raw):
    """Return a list of task dicts; ignores malformed pieces like the integration does."""
    tasks = []
    for piece in (raw or "").split(";"):
        if "-" not in piece:
            continue
        p = piece.split("-")
        if len(p) < 9:
            continue
        try:
            tid, suction, water = int(p[0]), int(p[6]), int(p[7])
        except ValueError:
            continue
        tasks.append({
            "id": tid,
            "enabled": p[1] in ("1", "2"),
            "invalid": p[1] == "3",
            "time": p[2],
            "repeats": p[3].zfill(7),
            "once": p[4] == "0",
            "map_id": p[5],
            "suction": suction,
            "water": water,
            "options": None if p[8] == "0" else p[8].split(","),
        })
    return tasks


def tasks_from_attribute(value):
    """Tasks from the HA `schedule` attribute. Live HA gives a list of dicts; the old CLI string also works."""
    if isinstance(value, str):
        return parse_schedule(value)
    tasks = []
    for item in value or []:
        if not isinstance(item, dict) or "id" not in item:
            continue
        try:
            tid, suction, water = int(item["id"]), int(item.get("suction_level", 0)), int(item.get("water_volume", 0))
        except (TypeError, ValueError):
            continue
        opts = item.get("options")
        tasks.append({
            "id": tid,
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
        if t["time"] not in (PLAN_TIME, EXTRA_TIME) and t["options"] is not None:
            problems.append(f'task {t["id"]} runs at {t["time"]}, plan is {PLAN_TIME} or {EXTRA_TIME}')
        if t["options"] is None:
            problems.append(f'task {t["id"]} has options 0 (looks like Global cleaning, cleans every room)')
    return problems


DAY_NAMES = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")  # repeats mask is Sunday first


def repeats_to_days(mask):
    """7 char mask, index 0 = Sunday ... 6 = Saturday; '1' means the task runs that day."""
    if not isinstance(mask, str) or len(mask) != 7 or set(mask) - {"0", "1"}:
        raise ValueError(f"repeats mask must be 7 chars of 0/1, got {mask!r}")
    return [DAY_NAMES[i] for i, ch in enumerate(mask) if ch == "1"]


def room_names(rooms, selected_map=None):
    """{room id: name} from the HA `rooms` attribute. Every map feeds the dict (a reused id keeps the
    last map's name, the old behaviour); the selected map's own names then win for the ids it lists."""
    maps = rooms if isinstance(rooms, dict) else {}
    names = {}
    for lst in maps.values():
        for r in lst or []:
            names[int(r["id"])] = r["name"]
    if selected_map in maps:
        for r in maps[selected_map] or []:
            names[int(r["id"])] = r["name"]
    return names


def decode_options(options, rooms, selected_map=None):
    """Decode a task's options list. None means Global cleaning (all rooms).

    Each room option is an integer: low byte = room id, byte 2 = flags (0x11 constant, shown raw),
    byte 3 = suction (0 Quiet, 1 Standard, 2 Intense, 3 Max), top byte 0x43; cycles are the low nibble of byte 2. Names come from the HA `rooms` attribute
    shaped {"MapName": [{"id": 2, "name": "Zone A"}, ...]}; pass the robot's selected map name to name rooms from that map first.
    """
    if options is None:
        return {"global": True, "rooms": [], "room_count": 0, "flags": None}
    names = room_names(rooms, selected_map)
    room_list = []
    flags = None
    for opt in options:
        value = int(opt)
        room_id = value & 0xFF
        flags = hex((value >> 8) & 0xFF)
        room_list.append({"id": room_id, "name": names.get(room_id, f"Room {room_id}"),
                          "suction": (value >> 16) & 0xFF, "cycles": (value >> 8) & 0x0F})
    return {"global": False, "rooms": room_list, "room_count": len(room_list), "flags": flags}


# --- dry-run builder: produces strings only, nothing here talks to the robot ---

ROOM_FLAG = 0x10   # byte 2 high nibble, 1 in every vacuum task (mode, mop never written); low nibble = cycles
ROOM_TOP = 0x43    # byte 4, constant in every observed room option

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
PLAN_FILE = CONFIG_DIR / "plan.json"           # the owner's real plan, gitignored
EXAMPLE_PLAN = CONFIG_DIR / "plan.example.json"  # synthetic, tracked


def _plan_object(p):
    """The parsed plan JSON; a top level that is not an object is a ValueError naming the file."""
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{p.name} must be a JSON object, got {type(data).__name__}")
    return data


def load_plan(path=PLAN_FILE, fallback=None):
    """Return (base_rooms, week_extras) from a plan JSON; day keys must be real days, missing days are empty."""
    p = Path(path)
    if not p.exists() and fallback is not None:
        p = Path(fallback)
    data = _plan_object(p)
    base, extras = data.get("base_rooms"), data.get("week_extras", {})
    if not isinstance(base, list) or not isinstance(extras, dict):
        raise ValueError(f"{p.name} needs base_rooms (list) and week_extras (object)")
    bad = [k for k in extras if k not in DAY_NAMES]
    if bad:
        raise ValueError(f"{p.name} week_extras days must come from {DAY_NAMES}, got {bad!r}")
    for day, rooms in extras.items():
        if not isinstance(rooms, list):  # a bare number or string would crash or split into letters
            raise ValueError(f"{p.name} week_extras for {day} must be a list of rooms, got {type(rooms).__name__}")
    return list(base), {day: list(extras.get(day, [])) for day in DAY_NAMES}


def load_plan_settings(path=PLAN_FILE, fallback=None):
    """{room name: (suction, cycles)} from the optional `settings` object of a plan JSON; rooms not listed stay Standard x1."""
    p = Path(path)
    if not p.exists() and fallback is not None:
        p = Path(fallback)
    out = {}
    settings = _plan_object(p).get("settings") or {}
    if not isinstance(settings, dict):
        raise ValueError(f"{p.name} settings must be an object, got {type(settings).__name__}")
    for name, pair in settings.items():
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError(f"{p.name} settings for {name} must be [suction, cycles], got {pair!r}")
        su, cy = pair
        if su not in range(4):
            raise ValueError(f"{p.name} settings for {name}: suction must be 0 to 3, got {su!r}")
        if cy not in range(1, 4):
            raise ValueError(f"{p.name} settings for {name}: cycles must be 1 to 3, got {cy!r}")
        out[name] = (su, cy)
    return out


PLAN_NAMES = ("BASE_ROOMS", "WEEK_EXTRAS", "PLAN_SETTINGS")


def _load_owner_plan():
    """Read the owner plan on first use, never at import. A broken owner plan prints one line and uses the example plan.
    A name already set on the module (a test override) is kept."""
    try:
        base, extras = load_plan(PLAN_FILE, fallback=EXAMPLE_PLAN)  # day -> extra rooms on top of the daily base
        settings = load_plan_settings(PLAN_FILE, fallback=EXAMPLE_PLAN)
    except json.JSONDecodeError as exc:  # a broken owner plan must not stop the run: one line, then the example plan
        print(f"dreame_sched: {PLAN_FILE.name} is not valid JSON ({exc}); using {EXAMPLE_PLAN.name}", file=sys.stderr)
        base, extras = load_plan(EXAMPLE_PLAN)
        settings = load_plan_settings(EXAMPLE_PLAN)
    except ValueError as exc:  # wrong-shape owner plan (JSONDecodeError is caught above): same one line, then the example plan
        print(f"dreame_sched: {exc}; using {EXAMPLE_PLAN.name}", file=sys.stderr)
        base, extras = load_plan(EXAMPLE_PLAN)
        settings = load_plan_settings(EXAMPLE_PLAN)
    for name, value in (("BASE_ROOMS", base), ("WEEK_EXTRAS", extras), ("PLAN_SETTINGS", settings)):
        globals().setdefault(name, value)


def _plan_value(name):
    """A plan value: a name already set on the module wins, otherwise the owner plan is read now."""
    if name not in globals():
        _load_owner_plan()
    return globals()[name]


def __getattr__(name):  # PEP 562: callers outside this module (edit_core, tests) read ds.BASE_ROOMS and friends, loaded on first read
    if name in PLAN_NAMES:
        return _plan_value(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def room_settings(options):
    """{room id: (suction, cycles)} read from existing room option integers (None gives {})."""
    return {int(o) & 0xFF: ((int(o) >> 16) & 0xFF, (int(o) >> 8) & 0x0F) for o in options or []}


def build_options(room_ids, suction=1, cycles=1, per_room=None):
    """One integer per room in cleaning order. Byte 3 is suction (0..3), byte 2 low nibble is cycles (1..3).
    per_room maps a room id to its own (suction, cycles); other rooms get the defaults (Standard x1)."""
    ids = list(room_ids)
    if not ids:
        raise ValueError("at least one room id is needed")
    out = []
    for rid in ids:
        if not isinstance(rid, int) or not 0 < rid < 256:
            raise ValueError(f"room id must be 1..255, got {rid!r}")
        su, cy = (per_room or {}).get(rid, (suction, cycles))
        if su not in range(4) or cy not in range(1, 4):
            raise ValueError(f"suction must be 0..3 and cycles 1..3, got {su!r}, {cy!r}")
        out.append(str(rid | ((ROOM_FLAG | cy) << 8) | (su << 16) | (ROOM_TOP << 24)))
    return out


def build_task(task_id, time_str, days, room_ids, map_id, suction=0, water=0, enabled=True, per_room=None):
    """Return one schedule task string in the integration's 9 field layout. Vacuum only: water must stay 0."""
    if water != 0:
        raise ValueError("vacuum only: a mop or water setting is never built")
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(time_str)):
        raise ValueError(f"time must be HH:MM, got {time_str!r}")
    bad = [x for x in days if x not in DAY_NAMES]
    if bad or not days:
        raise ValueError(f"days must come from {DAY_NAMES}, got {list(days)!r}")
    mask = "".join("1" if n in days else "0" for n in DAY_NAMES)
    opts = ",".join(build_options(room_ids, per_room=per_room))
    return f"{task_id}-{1 if enabled else 0}-{time_str}-{mask}-1-{map_id}-{suction}-{water}-{opts}"


def plan_week(room_ids_by_name, map_id, first_id=20, time_str=PLAN_TIME):
    """The seven day-tasks of the plan (base rooms plus the day's extras). Print only."""
    out = []
    for i, day in enumerate(DAY_NAMES):
        names = _plan_value("BASE_ROOMS") + _plan_value("WEEK_EXTRAS")[day]
        out.append(build_task(first_id + i, time_str, [day], [room_ids_by_name[n] for n in names], map_id))
    return out


def _loopback_url(url):
    """Rewrite a host that is exactly 'localhost' to 127.0.0.1.

    Windows urllib tries ::1 first and stalls ~2 s before falling back to IPv4.
    Any other host, a userinfo part, or no host is returned unchanged.
    """
    parts = urllib.parse.urlsplit(url)
    netloc = parts.netloc
    if "@" in netloc or parts.hostname != "localhost":
        return url
    # netloc is "localhost[:port]" in any case, so the first 9 chars are the host.
    return urllib.parse.urlunsplit(parts._replace(netloc="127.0.0.1" + netloc[len("localhost"):]))


def ha_get(path, settings):
    token = settings["token"]
    if not token or token == "YOUR_LONG_LIVED_TOKEN_HERE":
        raise SystemExit("Set ha_token in config/config.json or DORA_HA_TOKEN "
                         "(create a long-lived token in HA: Profile > Security).")
    req = urllib.request.Request(_loopback_url(settings["url"]) + path, headers={"Authorization": "Bearer " + token})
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


def cmd_build():
    settings = load_settings()
    attrs = ha_get("/api/states/" + settings["entity"], settings).get("attributes", {})
    names = {}
    for lst in (attrs.get("rooms") or {}).values():
        for r in lst or []:
            names[r["name"]] = int(r["id"])
    missing = sorted({n for ex in _plan_value("WEEK_EXTRAS").values() for n in ex} | set(_plan_value("BASE_ROOMS")) - set(names))
    missing = [n for n in missing if n not in names]
    if missing:
        print("rooms not found on the robot map (robot offline or not renamed yet):", ", ".join(missing))
        return 1
    map_id = attrs.get("selected_map_id")
    if map_id is None:
        print("the current floor is unknown (selected_map_id missing), so no task can be given a map id; refresh the robot state and try again")
        return 1
    print("DRY RUN, nothing is sent. Planned task strings:")
    for line in plan_week(names, map_id):
        print(line)
    return 0


def main(argv):
    if len(argv) >= 2 and argv[1] in ("parse", "read", "check", "build", "probe"):
        from doradeck_web import BUILD  # lazy: doradeck_web imports this module, so a top-level import would be circular
        b = BUILD
        print(f"DoraDeck {b['sha']} {b['date']}" + (" dirty" if b["dirty"] else ""), file=sys.stderr)
    if len(argv) >= 2 and argv[1] == "build":
        return cmd_build()
    if len(argv) >= 2 and argv[1] == "probe":
        import probe  # lazy: probe imports this module, so a top-level import would be circular
        return probe.main(argv[2:])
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
