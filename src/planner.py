"""planner: measure each room's floor area from the robot map and balance the weekly cleaning plan by minutes.

Pure logic, never talks to the robot or Home Assistant. Two steps:
  1. measure_areas(map attributes, map PNG): square metres per room. The map's calibration points give the
     exact pixel scale, so no reference room is needed. The rendered map hides parts of rooms behind name
     pills and icons; those pixels are filled back only where the same room lies on both sides of them.
  2. plan_week(areas, config): spreads the rooms over Mon..Sun so the longest day is as short as it can be,
     then so the days are as even as possible. Exact search, the problem is tiny (about 12 rooms, 7 days).

Reference values (minutes per m2, chair overhead, cap, pins) live in config/planner.json, never in code.
CLI: python src/planner.py areas|plan [--cache data/cache]
"""
import argparse
import hashlib
import io
import itertools
import json
import math
import sys
import threading
from datetime import datetime
from pathlib import Path

import numpy as np

import atomic_io

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
PLANNER_FILE = CONFIG_DIR / "planner.json"            # the owner's real values, gitignored
EXAMPLE_FILE = CONFIG_DIR / "planner.example.json"    # synthetic, tracked
UNITS_PER_METRE = 1000.0   # unverified: map units read as millimetres; the 13 m2 measured run in docs/RobotFacts.md checks it
NODE_BUDGET = 400_000      # search nodes before the best plan so far is returned (flagged exact: false)
FILL_REACH = 120          # px: how far a name pill may reach and still be filled from both sides
_PLAN_LOCK = threading.RLock()   # held around each read-modify-write of the owner's planner file

# shortcut: overlay colours of the Dreame Light scheme only, upgrade when another colour scheme is in use
OVERLAY_RGB = ((255, 211, 38), (121, 170, 255), (141, 210, 255), (150, 217, 141))
# floor colours are told apart by hue: yellow, green, light blue, blue (the robot's four room colours)
HUE_CLASSES = (("yellow", 25, 65), ("green", 66, 150), ("lightblue", 185, 211.99), ("blue", 211.99, 250))


class PlannerError(ValueError):
    pass


class UnmeasuredError(PlannerError):
    """Rooms with a box but no coloured floor: the map is drawn mid-clean, so their size is unknown, not zero."""


def _calibration(attrs):
    """(origin, axis x, axis y, units per px x, units per px y): vacuum units to map pixels."""
    try:
        pts = attrs["calibration_points"]
        o, px, py = pts[0], pts[1], pts[2]
        ox, oy = o["map"]["x"], o["map"]["y"]
        ax, ay = px["map"]["x"] - ox, px["map"]["y"] - oy
        bx, by = py["map"]["x"] - ox, py["map"]["y"] - oy
        sx, sy = px["vacuum"]["x"], py["vacuum"]["y"]
    except (KeyError, TypeError, IndexError):
        raise PlannerError("the map has no calibration points")
    if not sx or not sy:
        raise PlannerError("the map calibration has a zero vacuum unit")
    if (ax, ay) == (0, 0) or (bx, by) == (0, 0) or ax * by - ay * bx == 0:
        raise PlannerError("the map calibration is degenerate")
    return (ox, oy), (ax, ay), (bx, by), sx, sy


def _to_px(cal, vx, vy):
    (ox, oy), (ax, ay), (bx, by), sx, sy = cal
    return ox + vx / sx * ax + vy / sy * bx, oy + vx / sx * ay + vy / sy * by


def px_area_m2(attrs):
    """Square metres one map pixel covers, from the calibration vectors (axes may be rotated)."""
    _, (ax, ay), (bx, by), sx, sy = _calibration(attrs)
    if sx != sy:
        raise PlannerError("calibration units differ per axis")
    cell = abs(ax * by - ay * bx)        # px area of one (sx x sy) vacuum-unit square
    return (sx * sy) / cell / UNITS_PER_METRE ** 2


def _classify(rgba):
    """Per pixel: 0 not floor, else 1 + index into HUE_CLASSES. Overlay colours and greys are not floor."""
    from PIL import Image
    arr = np.asarray(rgba)
    hsv = np.asarray(Image.fromarray(arr[..., :3], "RGB").convert("HSV")).astype(np.float32)
    hue, sat = hsv[..., 0] * 360.0 / 255.0, hsv[..., 1] / 255.0
    opaque = arr[..., 3] == 255
    overlay = np.zeros(opaque.shape, bool)
    for r, g, b in OVERLAY_RGB:
        overlay |= (np.abs(arr[..., 0].astype(int) - r) <= 2) & (np.abs(arr[..., 1].astype(int) - g) <= 2) & (np.abs(arr[..., 2].astype(int) - b) <= 2)
    out = np.zeros(opaque.shape, np.int8)
    ok = opaque & ~overlay & (sat >= 0.06)
    for i, (_, lo, hi) in enumerate(HUE_CLASSES):
        out[ok & (hue >= lo) & (hue <= hi)] = i + 1
    return out


def _room_class(room):
    """Colour class of a room from its map colour index (0 blue, 1 yellow, 2 light blue, 3 green in this scheme)."""
    # shortcut: colour_index table observed on the Dreame Light scheme, upgrade when another scheme is in use
    return {0: "blue", 1: "yellow", 2: "lightblue", 3: "green"}.get(room.get("color_index"))


def _nearest_label(M, axis):
    """Nearest nonzero value before and after each cell along axis, with distances (big when none)."""
    n = M.shape[axis]
    idx = np.arange(n).reshape((-1, 1) if axis == 0 else (1, -1))
    nz = M != 0
    left = np.maximum.accumulate(np.where(nz, idx, -10 ** 6), axis=axis)
    right = np.flip(np.minimum.accumulate(np.flip(np.where(nz, idx, 10 ** 6), axis=axis), axis=axis), axis=axis)

    def take(pos):
        safe = np.clip(pos, 0, n - 1)
        return np.take_along_axis(M, safe, axis=axis)
    return take(left), take(right), idx - left, right - idx


def _fill_between(L, alpha):
    """Fill cells hidden by overlays: unlabeled but drawn (alpha > 0) cells with the same room on both sides
    along a row or a column, within FILL_REACH. Cells with nothing drawn (alpha 0) block the fill."""
    M = L.astype(np.int32)
    M[(L == 0) & (alpha == 0)] = -1                 # a real gap: never filled across
    out = L.copy()
    for axis in (1, 0):
        a, b, da, db = _nearest_label(M, axis)
        hit = (L == 0) & (alpha > 0) & (a > 0) & (a == b) & (da <= FILL_REACH) & (db <= FILL_REACH)
        out[hit & (out == 0)] = a[hit & (out == 0)]
    return out


def measure_areas(attrs, png):
    """{room name: {"m2": area, "px": n, "bbox_m2": box area}} for the visible rooms of the map."""
    from PIL import Image
    cal = _calibration(attrs)
    im = Image.open(io.BytesIO(png)).convert("RGBA")
    rgba = np.asarray(im)
    H, W = rgba.shape[:2]
    cls = _classify(im)
    rooms = [r for r in (attrs.get("rooms") or {}).values() if r.get("visibility") != "Hidden"]
    info = []
    for r in rooms:
        try:
            (x1, y1), (x2, y2) = _to_px(cal, r["x0"], r["y0"]), _to_px(cal, r["x1"], r["y1"])
            sx, sy = _to_px(cal, r["x"], r["y"])
            name = r["name"]
        except (KeyError, TypeError):
            continue
        k = _room_class(r)
        if k is None:
            continue
        info.append({"name": name, "cls": 1 + [c[0] for c in HUE_CLASSES].index(k),
                     "box": (min(x1, x2) - 4, min(y1, y2) - 4, max(x1, x2) + 4, max(y1, y2) + 4), "seed": (sx, sy)})
    ys, xs = np.mgrid[0:H, 0:W]
    L = np.zeros((H, W), np.int32)
    for c in {i["cls"] for i in info}:
        group = [(n, i) for n, i in enumerate(info) if i["cls"] == c]
        mask = cls == c
        px, py = xs[mask], ys[mask]
        if not len(px):
            continue
        dist = np.full((len(group), len(px)), np.inf)
        for g, (_, i) in enumerate(group):
            x0, y0, x1, y1 = i["box"]
            inside = (px >= x0) & (px <= x1) & (py >= y0) & (py <= y1)
            d = np.hypot(px - i["seed"][0], py - i["seed"][1])
            dist[g] = np.where(inside, d, np.inf)
        best = dist.argmin(axis=0)
        ok = np.isfinite(dist[best, np.arange(len(px))])
        L[py[ok], px[ok]] = np.array([n + 1 for n, _ in group])[best[ok]]
    filled = _fill_between(L, rgba[..., 3])
    cell = px_area_m2(attrs)
    out = {}
    for n, i in enumerate(info):
        x0, y0, x1, y1 = i["box"]
        count = int((filled == n + 1).sum())
        out[i["name"]] = {"m2": round(count * cell, 2), "px": count, "seen_m2": round(int((L == n + 1).sum()) * cell, 2),
                          "bbox_m2": round((x1 - x0 - 8) * (y1 - y0 - 8) * cell, 2)}
    return out


# ---------------------------------------------------------------- planning

def _read_planner(src):
    """The one read of a planner file, used by every load and setter. Empty, truncated or non-UTF-8 text, a top level
    that is not an object, and a room_settings or cleans_per_week that is not an object are PlannerError, so no
    caller merges a shape it cannot read and a setter never overwrites such a file."""
    try:
        raw = json.loads(src.read_text(encoding="utf-8"))
    except ValueError as e:  # JSONDecodeError and UnicodeDecodeError are both ValueError
        raise PlannerError(f"planner file is not valid JSON: {e}") from None
    if not isinstance(raw, dict):
        raise PlannerError(f"planner file must be a JSON object, got {type(raw).__name__}")
    for key in ("room_settings", "cleans_per_week"):
        if raw.get(key) is not None and not isinstance(raw[key], dict):
            raise PlannerError(f"{key} must be an object, got {type(raw[key]).__name__}")
    return raw


def load_config(path=None, fallback=None):
    p = Path(path or PLANNER_FILE)    # looked up at call time so tests can point it at a synthetic file
    if not p.exists():
        p = Path(fallback or EXAMPLE_FILE)
    cfg = _read_planner(p)
    return validate_config(cfg)


PLANNER_BACKUPS_KEEP = 30  # at most this many planner-*.json backups in a backup folder, the one just written included


def _prune_backups(backup_dir, just_written=None):
    """Delete the least recently written planner-*.json files so at most PLANNER_BACKUPS_KEEP remain, the just_written one included.

    Order is by file modification time, oldest first, with the name as tie-break. A hand-named or clock-skewed
    backup sorts late by name but is old by mtime, so it goes first and recent real saves survive. just_written
    is never deleted, and it is excluded from the age order so copy2's preserved source mtime cannot make it the
    oldest file and prune it at once."""
    def age(p):
        try:
            return (p.stat().st_mtime, p.name)
        except OSError:
            return (0.0, p.name)  # vanished under us: treat as oldest, the unlink below is then a no-op
    files = list(Path(backup_dir).glob("planner-*.json"))
    fresh = Path(just_written).name if just_written else None
    others = sorted((p for p in files if p.name != fresh), key=age)
    room = PLANNER_BACKUPS_KEEP - (len(files) - len(others))  # slots left for the other files
    for old in others[:max(0, len(others) - room)]:
        try:
            old.unlink()
        except OSError:
            pass  # kept; the next save tries again


def set_room_setting(name, suction, cycles, path=None, fallback=None, backup_dir=None, only=None):
    """Save one room's plan suction and cycles into the owner's planner file (local only, nothing goes to the robot).

    suction and cycles both None removes the room (robot default). The old file is copied to backup_dir first.
    only="suction" or "cycles" changes just that field: the partner value is the one in the file, read inside the lock,
    so a caller holding a stale pair cannot undo a concurrent edit. The merged pair is in the returned room_settings.
    Returns the new room_settings. Raises PlannerError on a value the planner would refuse."""
    import shutil
    p = Path(path or PLANNER_FILE)
    with _PLAN_LOCK:
        src = p if p.exists() else Path(fallback or EXAMPLE_FILE)
        raw = _read_planner(src)
        settings = dict(raw.get("room_settings") or {})
        if only in ("suction", "cycles") and name in settings:
            held = settings[name]
            if only == "suction" and suction is not None:
                cycles = held[1]
            elif only == "cycles" and cycles is not None:
                suction = held[0]
        if suction is None and cycles is None:
            settings.pop(name, None)
        else:
            settings[name] = [1 if suction is None else suction, 1 if cycles is None else cycles]
        raw["room_settings"] = settings
        validate_config(raw)  # refuse a bad value before anything is written
        if p.exists() and backup_dir:
            Path(backup_dir).mkdir(parents=True, exist_ok=True)
            made = Path(backup_dir) / f"planner-{datetime.now():%Y%m%d-%H%M%S-%f}.json"
            shutil.copy2(p, made)
            _prune_backups(backup_dir, just_written=made)
        atomic_io.atomic_write(p, json.dumps(raw, indent=2) + "\n")
        return validate_config(raw)["room_settings"]


def set_weekly(name, times, path=None, fallback=None, backup_dir=None):
    """Save how many times a week one room is cleaned (1 to 7, 7 is Daily; local to this app, nothing goes to the robot). None removes it (once a week)."""
    import shutil
    p = Path(path or PLANNER_FILE)
    with _PLAN_LOCK:
        src = p if p.exists() else Path(fallback or EXAMPLE_FILE)
        raw = _read_planner(src)
        weekly = dict(raw.get("cleans_per_week") or {})
        if times is None:
            weekly.pop(name, None)
        else:
            weekly[name] = times
        raw["cleans_per_week"] = weekly
        validate_config(raw)
        if p.exists() and backup_dir:
            Path(backup_dir).mkdir(parents=True, exist_ok=True)
            made = Path(backup_dir) / f"planner-{datetime.now():%Y%m%d-%H%M%S-%f}.json"
            shutil.copy2(p, made)
            _prune_backups(backup_dir, just_written=made)
        atomic_io.atomic_write(p, json.dumps(raw, indent=2) + "\n")
        return validate_config(raw)["cleans_per_week"]


def _per_week(name, v):
    """Per week is a whole number from 1 to 7 (7 is Daily). Real ints only: True and "2" are refused, not coerced."""
    if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 7:
        raise PlannerError(f"cleans_per_week for {name} must be a whole number from 1 to 7 (7 is Daily), got {v!r}")
    return v


def _room_list(cfg, key):
    """A list of room names. A bare string would split into characters, so it is refused."""
    v = cfg.get(key) or []
    if not isinstance(v, list):
        raise PlannerError(f"{key} must be a list of room names, got {type(v).__name__}")
    return list(v)


def _pair(name, v):
    """A room's [suction, cycles]: exactly two numbers in a list or tuple, never a string or a short list."""
    if not isinstance(v, (list, tuple)) or len(v) != 2:
        raise PlannerError(f"room_settings for {name} must be [suction, cycles], got {v!r}")
    return int(v[0]), int(v[1])


def validate_config(cfg):
    try:
        return _validate_config(cfg)
    except PlannerError:
        raise
    except (TypeError, ValueError, AttributeError, IndexError) as e:
        raise PlannerError(f"planner config has a bad value: {e}") from None


def _validate_config(cfg):
    if not isinstance(cfg, dict):
        raise PlannerError("planner config must be an object")
    out = {
        "min_per_m2": float(cfg.get("min_per_m2", 2.15)),
        "overhead_min": {str(k): float(v) for k, v in (cfg.get("overhead_min") or {}).items()},
        "min_per_m2_by_room": {str(k): float(v) for k, v in (cfg.get("min_per_m2_by_room") or {}).items()},
        "daily_base": _room_list(cfg, "daily_base"),
        "cleans_per_week": {str(k): _per_week(str(k), v) for k, v in (cfg.get("cleans_per_week") or {}).items()},
        "pinned_days": {str(k): list(v) for k, v in (cfg.get("pinned_days") or {}).items()},
        "forbidden_days": {str(k): list(v) for k, v in (cfg.get("forbidden_days") or {}).items()},
        "skip_rooms": _room_list(cfg, "skip_rooms"),
        "day_cap_min": float(cfg.get("day_cap_min", 90)),
        "double_gaps": [int(g) for g in (cfg.get("double_gaps") or [3, 4])],
        "area_override_m2": {str(k): float(v) for k, v in (cfg.get("area_override_m2") or {}).items()},
        "room_settings": {str(k): _pair(str(k), v) for k, v in (cfg.get("room_settings") or {}).items()},
    }
    for name, (su, cy) in out["room_settings"].items():
        if su not in range(4):
            raise PlannerError(f"room_settings for {name}: suction must be 0 to 3 (Quiet, Standard, Intense, Max), got {su}")
        if cy not in range(1, 4):
            raise PlannerError(f"room_settings for {name}: cycles must be 1 to 3, got {cy}")
    if any(v <= 0 for v in out["area_override_m2"].values()):
        raise PlannerError("area_override_m2 values must be positive")
    if out["min_per_m2"] <= 0:
        raise PlannerError("min_per_m2 must be positive")
    for key in ("pinned_days", "forbidden_days"):
        for name, days in out[key].items():
            bad = [d for d in days if d not in DAYS]
            if bad:
                raise PlannerError(f"{key} for {name}: days must come from {DAYS}, got {bad}")
    for g in out["double_gaps"]:
        if not 1 <= g <= 6:
            raise PlannerError(f"double_gaps must be 1 to 6, got {g}")
    return out


def room_minutes(name, m2, cfg):
    per = cfg["min_per_m2_by_room"].get(name, cfg["min_per_m2"])
    return round(m2 * per + cfg["overhead_min"].get(name, 0.0), 1)


def _adjacent(days):
    """Circularly adjacent pairs among a set of day indexes: Sun (6) and Mon (0) are adjacent."""
    s = set(days)
    return sum(1 for a in s if (a + 1) % 7 in s)


def _day_options(name, cfg, cleans):
    """Day index choices for one room: tuples of day indexes honouring pins and forbidden days.
    1 is one day. 2 is a pair spaced by double_gaps. 3 to 6 are every set of that size with the fewest adjacent days
    (none for 3, one for 4, three for 5, five for 6, before any restriction). 7 (Daily) is every allowed day."""
    pins = [DAYS.index(d) for d in cfg["pinned_days"].get(name, [])]
    banned = {DAYS.index(d) for d in cfg["forbidden_days"].get(name, [])}
    allowed = [d for d in range(7) if d not in banned]
    if cleans == 7:   # Daily: one option holding every allowed day (pins do not apply)
        return [tuple(allowed)] if allowed else []
    if cleans == 1:
        return [(d,) for d in (pins or allowed) if d not in banned]
    if cleans in (3, 4, 5, 6):
        sets = [c for c in itertools.combinations(allowed, cleans) if set(pins) <= set(c)]
        if not sets:
            return []
        fewest = min(_adjacent(c) for c in sets)
        return [c for c in sets if _adjacent(c) == fewest]
    pairs = set()
    for a in range(7):
        for g in cfg["double_gaps"]:
            b = (a + g) % 7
            if a != b and a not in banned and b not in banned:
                pairs.add(tuple(sorted((a, b))))
    if pins:
        pairs = {p for p in pairs if set(pins) <= set(p)}
    return sorted(pairs)


def _balance(items, start):
    """Best day choice for each item, minimising (longest day, sum of squares) of the loads that begin at start.
    items: [(name, minutes, options)], already in the order to search. Returns (one day tuple per item, exact).
    exact is False when NODE_BUDGET stopped the search and the best plan so far is returned."""
    if not items:
        return [], True
    best = {"key": (math.inf, math.inf), "assign": None}
    loads = list(start)
    chosen = []

    def lower(rem):
        return max(max(loads), (sum(loads) + rem) / 7)

    suffix = [0.0] * (len(items) + 1)
    for i in range(len(items) - 1, -1, -1):
        suffix[i] = suffix[i + 1] + items[i][1] * len(items[i][2][0])

    # greedy warm start: each room onto the option that leaves the lowest (longest day, sum of squares)
    for name, m, opts in items:
        pick = min(opts, key=lambda days: (max(loads[d] + m * (d in days) for d in range(7)),
                                           sum((loads[d] + m * (d in days)) ** 2 for d in range(7))))
        for d in pick:
            loads[d] += m
        chosen.append(pick)
    best["key"], best["assign"] = (round(max(loads), 6), round(sum(x * x for x in loads), 6)), list(chosen)
    loads[:] = list(start)
    chosen.clear()
    budget = {"nodes": 0, "stopped": False}

    def dfs(i):
        budget["nodes"] += 1
        if budget["nodes"] > NODE_BUDGET:
            budget["stopped"] = True
            return
        if budget["stopped"] or lower(suffix[i]) > best["key"][0] + 1e-9:
            return
        if i == len(items):
            key = (round(max(loads), 6), round(sum(x * x for x in loads), 6))
            if key < best["key"]:
                best["key"], best["assign"] = key, list(chosen)
            return
        name, m, opts = items[i]
        for days in opts:
            for d in days:
                loads[d] += m
            chosen.append(days)
            if max(loads) <= best["key"][0] + 1e-9:
                dfs(i + 1)
            chosen.pop()
            for d in days:
                loads[d] -= m

    dfs(0)
    return best["assign"], not budget["stopped"]


def _loads(items, assign, start):
    """The day loads after the chosen days of each item are added to start."""
    out = list(start)
    for (_, m, _), days in zip(items, assign):
        for d in days:
            out[d] += m
    return out


def plan_week(areas, cfg):
    """Balance the week. areas: {room: m2}. Returns {"days": [{day, early, extras, minutes}], "base", ...}.
    early = the 13:00 rooms: a saved Per week of 3 or more (7 included), and a daily base room with no saved count (every day).
    A saved count always wins over daily_base. They are placed first, on their own loads only.
    extras = the 14:00 rooms (Per week 1 or 2), balanced on top of the early loads.
    base = the rooms early on all seven days."""
    saved = cfg["cleans_per_week"]
    minutes = {r: room_minutes(r, a, cfg) for r, a in areas.items()}
    early_items, extra_items = [], []
    for r in sorted(areas, key=lambda r: -minutes[r]):
        if r in cfg["daily_base"] and r not in saved:
            early_items.append((r, minutes[r], [tuple(range(7))]))   # no saved count: every day, as before
            continue
        if r in cfg["skip_rooms"]:
            continue
        cleans = saved.get(r, 1)
        opts = _day_options(r, cfg, cleans)
        if not opts:
            raise PlannerError(f"no allowed day for {r}")
        (early_items if cleans >= 3 else extra_items).append((r, minutes[r], opts))
    early_items.sort(key=lambda it: -it[1] * len(it[2][0]))   # biggest weekly load first: tightest pruning
    extra_items.sort(key=lambda it: -it[1] * len(it[2][0]))
    early_assign, early_exact = _balance(early_items, [0.0] * 7)
    early_loads = _loads(early_items, early_assign, [0.0] * 7)
    extra_assign, extra_exact = _balance(extra_items, early_loads)
    final = _loads(extra_items, extra_assign, early_loads)
    early_by_day, extras_by_day = [[] for _ in range(7)], [[] for _ in range(7)]
    for (name, _, _), days in zip(early_items, early_assign):
        for d in days:
            early_by_day[d].append(name)
    for (name, _, _), days in zip(extra_items, extra_assign):
        for d in days:
            extras_by_day[d].append(name)
    every_day = [name for (name, _, _), days in zip(early_items, early_assign) if len(days) == 7]
    base = [r for r in cfg["daily_base"] if r in every_day] + [r for r in every_day if r not in cfg["daily_base"]]
    missing = [r for r in cfg["daily_base"] if r not in areas]
    days_out = [{"day": DAYS[d], "early": early_by_day[d], "extras": extras_by_day[d], "minutes": round(final[d], 1)} for d in range(7)]
    over = [x["day"] for x in days_out if x["minutes"] > cfg["day_cap_min"]]
    return {"base": base, "base_minutes": round(sum(minutes[r] for r in base), 1), "missing_base": missing, "days": days_out,
            "week_minutes": round(sum(final), 1), "longest": round(max(final), 1), "shortest": round(min(final), 1),
            "over_cap": over, "room_minutes": minutes, "exact": early_exact and extra_exact}


def analyse(attrs, png, cfg, last=None):
    """Areas from the map, then the balanced week. Raises PlannerError when the map cannot be measured.
    last = {room name: m2} from an earlier full measurement, used for rooms the map shows grey."""
    measured = measure_areas(attrs, png)
    if not measured:
        raise PlannerError("no rooms could be measured on the map")
    for n, v in measured.items():
        v["source"] = "map"
        v["rough"] = v["px"] and v["seen_m2"] < 0.5 * v["m2"]   # more than half hidden behind map labels
        if n in cfg["area_override_m2"]:
            v["m2"], v["source"] = cfg["area_override_m2"][n], "config"
        elif v["m2"] < 0.05 * v["bbox_m2"] and n in (last or {}):
            v["m2"], v["source"], v["rough"] = last[n], "last", False
    grey = sorted(n for n, v in measured.items() if v["source"] == "map" and v["m2"] < 0.05 * v["bbox_m2"])
    if grey:
        raise UnmeasuredError("the map does not show the size of: " + ", ".join(grey) + ". Try again when the robot has finished cleaning.")
    areas = {n: v["m2"] for n, v in measured.items()}
    plan = plan_week(areas, cfg)
    plan["areas"] = measured
    return plan


def summary(plan):
    """The small view of an analysis the page needs: minutes per day, week totals, rooms whose area is rough."""
    return {"days": [{"day": d["day"], "minutes": d["minutes"], "rooms": d["early"] + d["extras"]} for d in plan["days"]],
            "week_minutes": plan["week_minutes"], "longest": plan["longest"], "shortest": plan["shortest"],
            "over_cap": plan["over_cap"], "missing_base": plan["missing_base"],
            "rough": sorted(n for n, v in plan["areas"].items() if v.get("rough"))}


def png_sha256(png):
    """SHA-256 hex of the map PNG bytes: stored as png_sha256 in the map.json saved with that picture."""
    return hashlib.sha256(png).hexdigest()


def pair_ok(meta, png):
    """True when a saved map.json belongs to this PNG: its png_sha256 matches, or it has none (saved before the check, still loads)."""
    if not isinstance(meta, dict):
        return False
    want = meta.get("png_sha256")
    return want is None or want == png_sha256(png)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("areas", "plan"))
    ap.add_argument("--cache", default=str(Path(__file__).resolve().parent.parent / "data" / "cache"))
    a = ap.parse_args(argv)
    folder = Path(a.cache)
    try:
        meta = json.loads((folder / "map.json").read_text(encoding="utf-8"))
        png = (folder / "map.png").read_bytes()
        if not pair_ok(meta, png):
            raise ValueError("map.json does not belong to map.png")
        attrs = meta["attrs"]
        cfg = load_config()
        if a.cmd == "areas":
            for n, v in sorted(measure_areas(attrs, png).items(), key=lambda kv: -kv[1]["m2"]):
                print(f'{n:18s} {v["m2"]:6.2f} m2  (seen {v["seen_m2"]:5.2f}, box {v["bbox_m2"]:5.2f})  {room_minutes(n, v["m2"], cfg):5.1f} min')
        else:
            p = analyse(attrs, png, cfg)
            print("base:", ", ".join(p["base"]), f'({p["base_minutes"]} min)')
            for d in p["days"]:
                print(f'{d["day"]}  {d["minutes"]:5.1f} min  13:00 {", ".join(d["early"]) or "-"}  14:00 {", ".join(d["extras"]) or "-"}')
            print(f'week {p["week_minutes"]} min, longest {p["longest"]}, shortest {p["shortest"]}')
    except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError) as e:
        sys.stderr.write(f"planner: {type(e).__name__}: {e}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
