"""Background data collection while DoraDeck runs: facts Home Assistant does not keep and cannot give back later.

Every INTERVAL seconds (faster while the robot works) one shared /api/states read is turned into:
- the floor map stamps (floor_stamps), so a run can be tied to its floor;
- data/cache/collect/events.jsonl: one line each time the robot state or active floor changes;
- data/cache/collect/runs/<start epoch>.json per run: the floor it was on, the rooms it passed through in order
  (from the current-room sensor), its map path, battery at start and end, and the start and end times.
History reads these files: a run with a record shows its real floor and rooms instead of a guess.
Read-only towards the robot; the only writes are those local files (data/ is gitignored). Every failure is swallowed
so a bad read can never stop the server.
"""
import json
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import activity_merge
import atomic_io
import floor_stamps

INTERVAL = 20  # seconds between reads while idle
BUSY_INTERVAL = 8  # while cleaning or returning (the position moves every 6 s)
WORKING = ("cleaning", "returning")
PATH_KEEP = 4000  # points per run; a 2 h run is about 1200
RUNS_KEEP = 300
EVENTS_MAX = 400_000  # bytes; the file is cut to its newer half past this
MATCH = 600  # seconds either side of a history run's start for a record to belong to it


def _get(states, eid):
    return next((s for s in states or [] if isinstance(s, dict) and s.get("entity_id") == eid), None)


def observe(states, entity):
    """The facts one states reply holds: {state, floor, battery, room, pos}; absent facts are None."""
    dev = entity.split(".", 1)[-1]
    vac = _get(states, entity) or {}
    va = vac.get("attributes") or {}
    cam = (_get(states, "camera." + dev + "_map") or {}).get("attributes") or {}
    room = ((_get(states, "sensor." + dev + "_current_room") or {}).get("attributes") or {}).get("room_name")
    p = cam.get("vacuum_position")
    pos = [round(p["x"]), round(p["y"])] if isinstance(p, dict) and isinstance(p.get("x"), (int, float)) and isinstance(p.get("y"), (int, float)) else None
    bat = va.get("battery_level")
    if bat is None:  # the battery is its own sensor on this integration
        raw = (_get(states, "sensor." + dev + "_battery_level") or {}).get("state")
        bat = int(raw) if isinstance(raw, str) and raw.isdigit() else None
    err = (_get(states, "sensor." + dev + "_error") or {}).get("state")
    return {"state": vac.get("state"), "floor": va.get("selected_map"), "battery": bat, "error": err if err not in (None, "unknown", "unavailable") else None,
            "room": room if isinstance(room, str) and room else None, "pos": pos}


class Collector:
    def __init__(self, folder, entity):
        self.dir = Path(folder) / "collect"
        self.cache = Path(folder)
        self.entity = entity
        self.last = {}
        self.run = None  # the open run record
        self.down_since = None  # when the current unavailable reading began

    def _write_run(self):
        r = self.run
        if r:
            try:
                (self.dir / "runs").mkdir(parents=True, exist_ok=True)
                atomic_io.atomic_write(self.dir / "runs" / f"{int(r['start'])}.json", json.dumps(r))
            except OSError:
                pass

    def _event(self, now, o):
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            f = self.dir / "events.jsonl"
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"t": int(now), "state": o["state"], "floor": o["floor"], "battery": o["battery"], "error": o["error"]}) + "\n")
            if f.stat().st_size > EVENTS_MAX:
                lines = f.read_text(encoding="utf-8").splitlines()
                atomic_io.atomic_write(f, "\n".join(lines[len(lines) // 2:]) + "\n")
        except OSError:
            pass

    def step(self, states, now=None):
        """Take one reading. Returns True while the robot is working (the caller polls faster)."""
        now = time.time() if now is None else now
        o = observe(states, self.entity)
        floor_stamps.record(self.cache, floor_stamps.camera_stamps(states, self.entity))
        if (o["state"], o["floor"], o["error"]) != (self.last.get("state"), self.last.get("floor"), self.last.get("error")) and o["state"] is not None:
            self._event(now, o)
        working = o["state"] in WORKING
        if o["state"] == "unavailable":
            if self.down_since is None:
                self.down_since = now
        elif o["state"] is not None:
            self.down_since = None
        if working and self.run is None:
            self.run = {"start": now, "floor": o["floor"], "rooms": [], "path": [], "battery_start": o["battery"], "battery_end": o["battery"], "end": None}
        if self.run is not None:
            r = self.run
            dirty = False
            if o["floor"] and r["floor"] != o["floor"]:
                r["floor"], dirty = o["floor"], True
            if o["room"] and (not r["rooms"] or r["rooms"][-1] != o["room"]) and working:
                r["rooms"].append(o["room"]); dirty = True
            if o["pos"] and working and (not r["path"] or r["path"][-1][1:] != o["pos"]):
                r["path"].append([int(now)] + o["pos"]); del r["path"][:-PATH_KEEP]; dirty = True
            if o["battery"] is not None and o["battery"] != r["battery_end"]:
                r["battery_end"], dirty = o["battery"], True
            # back on the dock or any resting state ends the run; unavailable ends it only once it outlasts a blip,
            # and then at the outage start (the end it always had)
            if not working and o["state"] is not None and (o["state"] != "unavailable" or now - self.down_since >= activity_merge.BLIP_SECONDS):
                r["end"], dirty = (self.down_since if o["state"] == "unavailable" else now), True
                self._write_run()
                self.run, dirty = None, False
                self._prune()
            if dirty:
                self._write_run()
        if o["state"] is not None:
            self.last = o
        return working

    def _prune(self):
        try:
            files = sorted((self.dir / "runs").glob("*.json"), key=lambda p: int(p.stem) if p.stem.isdigit() else 0)
            for f in files[:-RUNS_KEEP]:
                f.unlink()
        except OSError:
            pass


def load_runs(folder):
    """Every saved run record, newest last. A bad file is skipped."""
    out = []
    try:
        for f in (Path(folder) / "collect" / "runs").glob("*.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(d, dict) and isinstance(d.get("start"), (int, float)) and not isinstance(d.get("start"), bool):
                out.append(d)
    except OSError:
        pass
    return sorted(out, key=lambda d: d["start"])


def apply_records(runs, records):
    """Give each history run that has a record within MATCH seconds of its start the record's floor and rooms seen live
    (r['floor'], r['floor_guess'] False, r['rooms_seen']). The nearest record wins."""
    for r in runs:
        ts = r.get("timestamp")
        if not isinstance(ts, (int, float)) or isinstance(ts, bool):
            continue
        best = min(records, key=lambda d: abs(d["start"] - ts), default=None)
        if best is None or abs(best["start"] - ts) > MATCH:
            continue
        if best.get("floor"):
            r["floor"], r["floor_guess"] = floor_stamps.short_name(best["floor"]), False
        rooms = list(dict.fromkeys(x for x in best.get("rooms") or [] if isinstance(x, str)))  # a path revisits rooms: list each once
        if rooms:
            r["rooms_seen"] = rooms
    return runs


def start(states_source, folder, entity):
    """Run the collector on a daemon thread. states_source() is the server's shared /api/states read."""
    c = Collector(folder, entity)

    def loop():
        busy = False
        while True:
            try:
                busy = c.step(states_source())
            except Exception as e:  # a failed read (HA down, bad reply) is skipped, never fatal
                sys.stderr.write(f"{datetime.now():%H:%M:%S} collector: {type(e).__name__}\n")
                busy = False
            time.sleep(BUSY_INTERVAL if busy else INTERVAL)

    t = threading.Thread(target=loop, name="collector", daemon=True)
    t.start()
    return c
