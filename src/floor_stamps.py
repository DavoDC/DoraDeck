"""Which floor a cleaning run was on, for the History tab.

The history sensor has no floor field and Home Assistant's recorder keeps nothing for the map entities, but each saved
floor's map camera carries an updated_at stamp that moves when the robot runs on that floor (checked: the upper floor
camera stamp sat 36 s before a whole-home run started, the lower floor one at the end of a room run). Only the latest
stamp per floor exists, so DoraDeck keeps every stamp it has seen in data/cache/floor_stamps.json and a run is tied to
the floor whose stamp is nearest its start or end, within WINDOW seconds. Runs from before DoraDeck saw a stamp get no floor.
Read-only towards the robot; the only write is that small local file.
"""
import json
import re
from datetime import datetime
from pathlib import Path

import atomic_io

WINDOW = 600  # seconds either side of a run's start or end; a scheduled run and its map save are minutes apart at most
KEEP = 300  # stamps kept per floor
FILE = "floor_stamps.json"


def camera_stamps(states, entity):
    """{floor name: epoch seconds} from the saved-floor cameras (camera.<device>_map_<n>) in a /api/states reply."""
    dev = re.escape(str(entity).split(".", 1)[-1])
    numbered = re.compile(r"^camera\." + dev + r"_map_\d+$")
    out = {}
    for s in states or []:
        if not isinstance(s, dict) or not numbered.match(str(s.get("entity_id", ""))):
            continue
        a = s.get("attributes") or {}
        name = str(a.get("map_name") or "").strip()
        try:
            at = datetime.fromisoformat(str(a.get("updated_at"))).timestamp()  # naive stamp = the server's local time
        except (ValueError, OverflowError, OSError):
            continue
        if name:
            out[name] = at
    return out


def load(cache_dir):
    try:
        d = json.loads((Path(cache_dir) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(d, dict):
        return {}
    return {k: [x for x in v if isinstance(x, (int, float)) and not isinstance(x, bool)] for k, v in d.items() if isinstance(v, list)}


def record(cache_dir, stamps):
    """Add each floor's current stamp when it differs from the last one kept; returns the whole store. A failed write is not an error."""
    store = load(cache_dir)
    changed = False
    for name, at in stamps.items():
        seen = store.setdefault(name, [])
        if not seen or abs(seen[-1] - at) > 1:
            seen.append(at)
            del seen[:-KEEP]
            changed = True
    if changed:
        try:
            atomic_io.atomic_write(Path(cache_dir) / FILE, json.dumps(store))
        except OSError:
            pass
    return store


def short_name(name):
    """'UpperMap' shows as 'Upper'."""
    return re.sub(r"(?i)\s*map$", "", str(name)).strip() or str(name)


def tag_runs(runs, store):
    """Set run['floor'] (short floor name, or None) on every run: the floor with a stamp nearest the run's start or end inside WINDOW."""
    for r in runs:
        edges = [e for e in (r.get("timestamp"), r.get("end")) if isinstance(e, (int, float)) and not isinstance(e, bool)]
        best, floor = WINDOW + 1, None
        for name, stamps in store.items():
            for at in stamps:
                gap = min((abs(at - e) for e in edges), default=WINDOW + 1)
                if gap < best:
                    best, floor = gap, name
        r["floor"] = short_name(floor) if floor and best <= WINDOW else None
    return runs


def infer_from_rooms(runs, floors):
    """A run with no stamped floor but a guessed room list (r['guess']['rooms'], from the schedule) gets the one floor that has
    every one of those room names; r['floor_guess'] is then True. floors is the name store's {floor: {room id: name}}.
    A room list that fits two floors, or none, or a whole-home run, stays without a floor."""
    sets = {fl: {str(n).strip().casefold() for n in (names or {}).values()} for fl, names in (floors or {}).items()}
    for r in runs:
        r.setdefault("floor_guess", False)
        g = r.get("guess")
        if r.get("floor") or not isinstance(g, dict) or g.get("global"):
            continue
        want = {str(x.get("name") if isinstance(x, dict) else x).strip().casefold() for x in g.get("rooms") or []}
        fits = [fl for fl, have in sets.items() if want and want <= have]
        if len(fits) == 1:
            r["floor"], r["floor_guess"] = short_name(fits[0]), True
    return runs
