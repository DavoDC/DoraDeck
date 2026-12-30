"""edit_core: pure editing logic for the DoraDeck editor. Never talks to the robot or Home Assistant.

A draft is two lists: adds (new tasks: days, time, room ids) and deletes (task ids). Editing a task is a
delete plus an add, because the robot has no edit action. preview() validates a draft and shows exactly
what would be sent; nothing here sends anything.
"""
import re

import dreame_sched as ds

DISPLAY_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def rooms_list(attrs):
    """The rooms of the selected map, each id once. With no selected map (or one the rooms do not list) every map feeds it, first map wins a reused id."""
    maps = attrs.get("rooms") or {}
    sel = attrs.get("selected_map")
    lists = [maps[sel]] if sel is not None and sel in maps else list(maps.values())
    out, seen = [], set()
    for lst in lists:
        for r in lst or []:
            rid = int(r["id"])
            if rid not in seen:
                seen.add(rid)
                out.append({"id": rid, "name": r["name"]})
    return out


def _tasks(attrs):
    return ds.tasks_from_attribute(attrs.get("schedule"))


def _days(t):
    """A task's days, or [] when its repeats mask is malformed (its days stay unknown)."""
    try:
        return ds.repeats_to_days(t["repeats"])
    except ValueError:
        return []


def next_ids(attrs, n):
    used = {t["id"] for t in _tasks(attrs)}
    start = max(used | {0}) + 1
    return list(range(start, start + n))


def _map_id(attrs):
    """The selected floor's map id. Never a guess: a schedule written to the wrong floor cleans the wrong rooms."""
    mid = attrs.get("selected_map_id")
    if mid is None:
        raise ValueError("the current floor is unknown, so the task cannot be given a map id; refresh the robot state and try again")
    return mid


def _build(attrs, names, tid, a, label, keep=None):
    """One task string from a draft entry; `keep` is the existing task whose suction, water and state stay."""
    if not isinstance(a, dict):
        return None, f"{label} {tid}: not a task"
    rooms = a.get("rooms") or []
    try:
        if len(set(rooms)) != len(rooms):
            raise ValueError("a room is ticked twice")
        unknown = [r for r in rooms if r not in names]
        if unknown:
            raise ValueError(f"unknown room id {unknown[0]}")
        extra = {} if keep is None else {"suction": keep["suction"], "water": keep["water"],
                                         "enabled": keep["enabled"],
                                         "per_room": ds.room_settings(keep.get("options"))}
        if "enabled" in a:
            extra["enabled"] = bool(a["enabled"])
        chosen = {}
        for rid, pair in (a.get("settings") or {}).items():
            su, cy = pair
            if su not in range(4):
                raise ValueError("suction must be Quiet, Standard, Intense or Max")
            if cy not in range(1, 4):
                raise ValueError("cycles must be 1, 2 or 3")
            chosen[int(rid)] = (su, cy)
        if chosen:
            extra["per_room"] = {**extra.get("per_room", {}), **chosen}
        s = ds.build_task(tid, a.get("time", ""), a.get("days") or [], rooms, _map_id(attrs), **extra)
    except (ValueError, TypeError, AttributeError) as e:
        return None, f"{label} {tid}: {e}"
    return {"id": tid, "string": s, "days": list(a["days"]), "time": a["time"],
            "room_names": [names[r] for r in rooms],
            "enabled": extra.get("enabled", True)}, None


MAX_TASKS = 10  # the Dreame app refused an 11th task (screenshot 2026-12-05); exact robot cap unconfirmed


# --- room names per floor: a room id means a different room on each floor, so a name is looked up per floor ---
_GENERIC = re.compile(r"^Room \d+$")


def empty_store():
    return {"floors": {}, "map_ids": {}}


def learn_floor(store, floor, names, map_id=None):
    """Remember {room id: name} for a floor (and which map id it is). A real name is never replaced by a 'Room N' default."""
    if not floor:
        return store
    have = store["floors"].setdefault(floor, {})
    for rid, name in (names or {}).items():
        name = str(name or "").strip()
        if not name or name == "FALSE":
            continue
        old = have.get(str(rid))
        if old is None or not _GENERIC.match(name) or _GENERIC.match(old):
            have[str(rid)] = name
    if map_id is not None and str(map_id).isdigit():
        store["map_ids"][str(map_id)] = floor
    return store


def learn_attrs(store, attrs):
    """Learn every floor listed in the vacuum's `rooms` attribute, plus the selected floor's map id."""
    for floor, lst in ((attrs or {}).get("rooms") or {}).items():
        learn_floor(store, floor, {r["id"]: r["name"] for r in lst or [] if "id" in r and "name" in r})
    sel, mid = (attrs or {}).get("selected_map"), (attrs or {}).get("selected_map_id")
    if sel and mid is not None and str(mid).isdigit():
        store["map_ids"][str(mid)] = sel
    return store


def names_for_map(store, map_id):
    """{room id (int): name} for a task's floor. A known floor answers only from its own names; an unknown floor
    merges all floors, a real name winning over a 'Room N' default."""
    floor = store["map_ids"].get(str(map_id))
    if floor in store["floors"]:
        return {int(k): v for k, v in store["floors"][floor].items()}
    out = {}
    for names in store["floors"].values():
        for k, v in names.items():
            if int(k) not in out or (_GENERIC.match(out[int(k)]) and not _GENERIC.match(v)):
                out[int(k)] = v
    return out


def floor_of(store, map_id):
    return store["map_ids"].get(str(map_id))


def _copy_store(store):
    s = empty_store()
    for fl, n in ((store or {}).get("floors") or {}).items():
        s["floors"][fl] = dict(n)
    s["map_ids"].update((store or {}).get("map_ids") or {})
    return s


def _task_room_names(t, names):
    """Room names of a robot task in cleaning order; a room the robot does not list falls back to 'Room N'."""
    if t["options"] is None:
        return []
    return [names.get(int(o) & 0xFF, f"Room {int(o) & 0xFF}") for o in t["options"]]


def preview(attrs, adds, deletes, edits=(), reasons=None, names_store=None):
    """Validate a draft. `reasons` = {"deletes": {task id: why}}; adds and edits carry their own optional "reason".
    Every row comes back with a short reason, and delete rows name their rooms."""
    del_reasons = (reasons or {}).get("deletes") or {}
    names = ds.room_names(attrs.get("rooms"), attrs.get("selected_map"))
    store = learn_attrs(_copy_store(names_store), attrs)
    existing = {t["id"]: t for t in _tasks(attrs)}
    errors, warnings, new_tasks, dels, edited = [], [], [], [], []
    ids = next_ids(attrs, len(adds))
    for tid, a in zip(ids, adds):
        built, err = _build(attrs, names, tid, a, "new task")
        if built:
            built["reason"] = str(a.get("reason") or "new task you added")
        (errors.append(err) if err else new_tasks.append(built))
    for a in edits:
        if not isinstance(a, dict):
            errors.append("edited task: not a task")
            continue
        tid = a.get("id")
        if tid not in existing:
            errors.append(f"task {tid} is not on the robot")
        elif tid in set(deletes):
            errors.append(f"task {tid} is both edited and deleted")
        else:
            built, err = _build(attrs, names, tid, a, "edited task", keep=existing[tid])
            if built:
                built["reason"] = str(a.get("reason") or "you changed it")
            (errors.append(err) if err else edited.append(built))
    for d in deletes:
        t = existing.get(d)
        if t is None:
            errors.append(f"task {d} is not on the robot")
            continue
        dels.append({"id": d, "time": t["time"], "days": _days(t),
                     "global": t["options"] is None, "room_names": _task_room_names(t, names_for_map(store, t["map_id"])),
                     "reason": str(del_reasons.get(d) or del_reasons.get(str(d)) or "you removed it")})
    after = len(existing) - len(set(deletes) & set(existing)) + len(new_tasks)
    if after > MAX_TASKS:
        errors.append(f"The robot holds at most {MAX_TASKS} tasks and this would leave {after}. Delete {after - MAX_TASKS} first.")
    if errors:
        return {"ok": False, "errors": errors, "warnings": warnings, "new_tasks": [], "edits": [],
                "deletes": []}
    covered = set()
    gone = set(deletes) | {e["id"] for e in edited}
    for tid, t in existing.items():
        if tid not in gone:
            covered.update(_days(t))
    for t in new_tasks + edited:
        covered.update(t["days"])
    for day in DISPLAY_DAYS:
        if day not in covered:
            warnings.append(f"{day} would have no tasks")
    return {"ok": True, "errors": [], "warnings": warnings, "new_tasks": new_tasks, "edits": edited,
            "deletes": dels}


def map_layout(cam):
    """Room boxes in map-image pixels from the map camera's attributes (read-only, no robot call).

    The camera gives each room a box in robot units and three calibration points that tie robot units
    to image pixels, so a linear map covers any rotation. Hidden rooms are left out."""
    if not isinstance(cam, dict):  # attributes that are not an object (a JSON list) give no rooms
        return {"rooms": []}
    try:
        pts = (cam or {}).get("calibration_points") or []
        o, px, py = (pts[i] for i in range(3))
        ox, oy = o["map"]["x"], o["map"]["y"]
        ax, ay = px["map"]["x"] - ox, px["map"]["y"] - oy
        bx, by = py["map"]["x"] - ox, py["map"]["y"] - oy
        sx, sy = px["vacuum"]["x"], py["vacuum"]["y"]
    except (KeyError, TypeError, IndexError, StopIteration, ValueError):
        return {"rooms": []}
    if not sx or not sy:   # zero vacuum units give no scale: no rooms, never a guessed 1000
        return {"rooms": []}

    def to_px(vx, vy):
        return ox + vx / sx * ax + vy / sy * bx, oy + vx / sx * ay + vy / sy * by

    out = []
    for r in ((cam or {}).get("rooms") or {}).values():
        if r.get("visibility") == "Hidden":
            continue
        try:
            (x1, y1), (x2, y2) = to_px(r["x0"], r["y0"]), to_px(r["x1"], r["y1"])
            mode = room_mode(r)
            out.append({"id": int(r["room_id"]), "name": r["name"], "x": round(min(x1, x2)), "y": round(min(y1, y2)),
                        "w": round(abs(x2 - x1)), "h": round(abs(y2 - y1)), "mode": mode, "mode_name": MODE_NAMES.get(mode),
                        "color": ROOM_COLORS.get(r.get("color_index"))})
        except (KeyError, TypeError, ValueError):
            continue
    layout = {"rooms": out}
    try:  # where the robot icon sits in the image, so the page can animate its sleep marks there
        vp = cam["vacuum_position"]
        rx, ry = to_px(vp["x"], vp["y"])
        layout["robot"] = {"x": round(rx), "y": round(ry)}
        ang = vp.get("a")
        if isinstance(ang, (int, float)) and not isinstance(ang, bool):
            layout["robot"]["a"] = ang  # heading in robot units (degrees); the page maps it through calib
    except (KeyError, TypeError, ValueError):
        pass
    try:  # the dock icon the integration paints into the image; the page draws its own there
        cp = cam["charger_position"]
        cx, cy = to_px(cp["x"], cp["y"])
        layout["charger"] = {"x": round(cx), "y": round(cy)}
    except (KeyError, TypeError, ValueError):
        pass
    # the same transform for the page's live marker: px = o + vx/s.x*a + vy/s.y*b (robot units in, image px out)
    layout["calib"] = {"o": [ox, oy], "a": [ax, ay], "b": [bx, by], "s": [sx, sy]}
    layout["unit_px"] = ((ax * ax + ay * ay) ** 0.5 / sx + (bx * bx + by * by) ** 0.5 / sy) / 2  # image px per robot unit
    return layout


# Measured on the integration's map: at 80 px per 1000 robot units the baked robot disc (with its pale halo) is 29 px
# across the radius and the baked dock disc 28 px. Both scale with the map's own px per unit.
ICON_REF_UNIT_PX = 0.08
ROBOT_ICON_R, DOCK_ICON_R = 29, 28


def map_icon_discs(layout):
    """[(x, y, r)] in image px of the icons baked into the map PNG, from a map_layout (robot first, then the dock)."""
    k = (layout.get("unit_px") or ICON_REF_UNIT_PX) / ICON_REF_UNIT_PX
    out = []
    for key, r in (("robot", ROBOT_ICON_R), ("charger", DOCK_ICON_R)):
        p = layout.get(key)
        if p:
            out.append((p["x"], p["y"], max(1, round(r * k))))
    return out


def erase_discs(png, discs, pad=2):
    """The PNG with each disc (x, y, r) painted over, r + pad px wide, with the median colour of the opaque ring just outside it.

    Pixels outside the discs are never touched. A disc off the image, with no opaque ring, or a PNG that cannot be read
    leaves the input unchanged (the input bytes are returned as they came)."""
    import io

    import numpy as np
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(png)).convert("RGBA")
        a = np.array(im)
    except Exception:
        return png
    h, w = a.shape[:2]
    changed = False
    for x, y, r in discs:
        try:
            x, y, r = int(round(x)), int(round(y)), int(r) + pad
        except (TypeError, ValueError):
            continue
        if r < 1 + pad or x + r < 0 or y + r < 0 or x - r >= w or y - r >= h:
            continue
        x0, x1, y0, y1 = max(0, x - r - 4), min(w, x + r + 5), max(0, y - r - 4), min(h, y + r + 5)
        yy, xx = np.mgrid[y0:y1, x0:x1]
        d2 = (xx - x) ** 2 + (yy - y) ** 2
        sub = a[y0:y1, x0:x1]
        ring = (d2 > r * r) & (d2 <= (r + 4) ** 2) & (sub[..., 3] > 0)
        if not ring.any():
            continue
        px = sub[ring].astype(int)
        core = sub[(d2 <= max(4, r - 8) ** 2) & (sub[..., 3] > 0)].astype(int)  # a baked icon has a flat core of ONE colour that the surroundings lack
        if len(core) == 0:
            continue
        cols, cnt = np.unique(core, axis=0, return_counts=True)
        if cnt.max() < 0.85 * len(core) or (np.abs(px - cols[cnt.argmax()]).sum(axis=1) == 0).mean() > 0.25:
            continue  # no icon here (the camera stopped baking the robot): painting would gouge a fake disc out of the map
        med = np.median(px, axis=0)
        fill = px[np.abs(px - med).sum(axis=1).argmin()]  # the ring pixel nearest the median, so no new blended colour appears
        sub[(d2 <= r * r) & (sub[..., 3] > 0)] = fill.astype(np.uint8)
        changed = True
    if not changed:
        return png
    buf = io.BytesIO()
    Image.fromarray(a, "RGBA").save(buf, "PNG")
    return buf.getvalue()


def plan_edit(attrs, week=None, settings=None):
    """The weekly plan as a draft: one 13:00 task per distinct set of early rooms (days that share a set share one task), one 14:00 task per day that has extra rooms, and deleting every task now on the robot.
    week = (early {day: [rooms]}, extras {day: [rooms]}) from the planner; None uses the plan file (the base rooms every day).
    settings = {room name: (suction, cycles)}; None uses the plan file's settings. Rooms not listed stay at the robot default.
    A plan that would leave more than MAX_TASKS tasks on the robot is refused: the result has no adds or deletes, only an error sentence."""
    settings = ds.PLAN_SETTINGS if settings is None else settings
    if week:
        early, extras = week
    else:
        early, extras = {day: list(ds.BASE_ROOMS) for day in DISPLAY_DAYS}, ds.WEEK_EXTRAS
    by_name = {r["name"]: r["id"] for r in rooms_list(attrs)}
    needed = {n for names in early.values() for n in names} | {n for ex in extras.values() for n in ex}
    missing = sorted(needed - set(by_name))
    if missing:
        return {"adds": [], "deletes": [], "missing": missing}
    adds = []

    def add_task(days, time, names):
        add = {"days": list(days), "time": time, "rooms": [by_name[n] for n in names]}
        planned = {str(by_name[n]): list(settings[n]) for n in names if n in settings}
        if planned:
            add["settings"] = planned
        adds.append(add)

    early_sets = {}   # sorted room names -> (rooms in their first order, days that clean exactly these rooms at PLAN_TIME)
    for day in DISPLAY_DAYS:
        names = list(early.get(day) or [])
        if names:
            early_sets.setdefault(tuple(sorted(names)), (names, []))[1].append(day)
    for names, days in early_sets.values():
        add_task(days, ds.PLAN_TIME, names)
        when = "every day" if len(days) == len(DISPLAY_DAYS) else ", ".join(days)
        adds[-1]["reason"] = f"plan cleans these rooms on {when} at {ds.PLAN_TIME}"
    for day in DISPLAY_DAYS:
        if extras.get(day):
            add_task([day], ds.EXTRA_TIME, list(extras[day]))
            adds[-1]["reason"] = f"plan cleans these rooms on {day} at {ds.EXTRA_TIME}"

    # A planned task that the robot already holds (same everything but the id) stays untouched: no delete, no re-add.
    names = {v: k for k, v in by_name.items()}
    existing = {}
    for t in _tasks(attrs):
        opts = ",".join(t["options"]) if t["options"] else "0"
        tail = f'{1 if t["enabled"] else 0}-{t["time"]}-{t["repeats"]}-{0 if t["once"] else 1}-{t["map_id"]}-{t["suction"]}-{t["water"]}-{opts}'
        existing.setdefault(tail, []).append(t["id"])
    kept, fresh = set(), []
    for a in adds:
        built, _err = _build(attrs, names, 0, a, "task")
        tail = built["string"].split("-", 1)[1] if built else None
        if tail in existing and existing[tail]:
            kept.add(existing[tail].pop(0))
        else:
            fresh.append(a)
    # A task at a time the plan uses is replaced by the plan; a task at any other time is not in the plan, so it is kept unless the owner unticks Keep.
    plan_times = {a["time"] for a in adds}
    deletes, reasons, unknown = [], {}, []
    for t in _tasks(attrs):
        if t["id"] in kept:
            continue
        if t["time"] in plan_times:
            deletes.append(t["id"])
            reasons[t["id"]] = f"plan replaces your {t['time']} task with its own {t['time']} tasks"
        else:
            unknown.append({"id": t["id"], "time": t["time"], "days": _days(t),
                            "global": t["options"] is None, "room_names": _task_room_names(t, names_for_map(learn_attrs(empty_store(), attrs), t["map_id"]) or names),
                            "reason": "not in the plan"})
    total = len(adds) + len(unknown)   # every planned task, plus the tasks the plan does not know and keeps
    if total > MAX_TASKS:
        return {"adds": [], "deletes": [], "missing": [],
                "error": f"The plan needs {total} tasks on the robot, and the robot holds at most {MAX_TASKS}. Remove {total - MAX_TASKS} of your other tasks first."}
    return {"adds": fresh, "deletes": sorted(deletes), "delete_reasons": reasons, "unknown": unknown, "missing": []}


SUCTION_NAMES = ("Quiet", "Standard", "Intense", "Max")
ROOM_COLORS = {0: "blue", 1: "yellow", 2: "lightblue", 3: "green"}  # the map camera's color_index, same table as planner.py
MODE_NAMES = {0: "Vac", 1: "Mop", 2: "Vac & Mop", 3: "Mop after vac"}  # the map camera's cleaning_mode codes


def room_mode(r):
    """A room's cleaning mode (0 to 3) from its map camera entry, or None. The live floor often has no cleaning_mode key."""
    m = (r or {}).get("cleaning_mode")
    return m if isinstance(m, int) and not isinstance(m, bool) and m in MODE_NAMES else None


def room_table(cam, analysis=None, settings=None, weekly=None, daily=(), live=None):
    """One row per visible room for the Map tab table: area, minutes, the plan's suction and cycles, and the map's cleaning order.

    `analysis` is planner.analyse output (area and minutes), `settings` is config room_settings. Either may be missing;
    the cells are then None and the page shows a dash. Read-only."""
    areas = (analysis or {}).get("areas") or {}
    mins = (analysis or {}).get("room_minutes") or {}
    settings = settings or {}
    weekly = weekly or {}
    rows = []
    for key, r in ((cam or {}).get("rooms") or {}).items():
        if r.get("visibility") == "Hidden":
            continue
        name = r.get("name")
        su, cy = settings.get(name, (None, None))
        lsu, lcy = (live or {}).get(name, (None, None))  # the robot's own values win; the plan only fills a gap
        su, cy = (lsu if lsu is not None else su), (lcy if lcy is not None else cy)
        try:
            order = int(r.get("order") or 0)
        except (TypeError, ValueError):
            order = 0
        try:
            rid = int(r.get("room_id", key))
        except (TypeError, ValueError):
            rid = None
        mode = room_mode(r)
        saved_wk = weekly.get(name)  # a saved Per week wins over the schedule's daily set; with none saved, the daily set decides
        is_daily = saved_wk == 7 or (saved_wk is None and name in daily)
        rows.append({"id": rid, "suction_id": su, "name": name, "m2": (areas.get(name) or {}).get("m2"), "rough": bool((areas.get(name) or {}).get("rough")),
                     "minutes": mins.get(name), "suction": SUCTION_NAMES[su] if su is not None else None,
                     "cycles": cy, "order": order or None,
                     "weekly": 7 if is_daily else int(saved_wk or 1), "daily": is_daily,
                     "mode": mode, "mode_name": MODE_NAMES.get(mode)})
    rows.sort(key=lambda x: str(x["name"]))
    return rows


LIVE_SUCTION = {"quiet": 0, "standard": 1, "strong": 2, "turbo": 3}  # the integration's per-room select options, in the robot's 0 to 3 order


def live_room_settings(read_state, entity_id, room_id):
    """The robot's own (suction 0-3, passes 1-3) for one room, read from the integration's per-room select entities.

    `read_state(entity_id)` returns the state text or None. Either part is None when the entity is missing or unavailable."""
    dev = str(entity_id).split(".", 1)[-1]
    su = LIVE_SUCTION.get(str(read_state(f"select.{dev}_room_{int(room_id)}_suction_level") or "").lower())
    raw = str(read_state(f"select.{dev}_room_{int(room_id)}_cleaning_times") or "")
    cy = int(raw[0]) if len(raw) == 2 and raw[0] in "123" and raw[1] == "x" else None
    return su, cy


def sequence_after(orders, room_id, new_order):
    """The cleaning-order list (room ids, first to last) after giving one room a new place.

    `orders` is {room id: order number, 0 or None for unnumbered}. `new_order` is 1 for first, None to leave the room
    out of the order. Other rooms keep their relative order. Returns a list of ids; [] turns the custom order off."""
    ranked = sorted((int(o), int(i)) for i, o in orders.items() if re.fullmatch(r"[0-9]+", str(o).strip()) and int(o) and int(i) != int(room_id))
    ids = [i for _, i in ranked]
    if new_order:
        ids.insert(min(max(int(new_order), 1) - 1, len(ids)), int(room_id))
    return ids


def crop_map(png, layout, pad=10, tol=12):
    """The map image without its empty border, and the layout shifted to match.

    The background is the colour of the image corners; the crop box holds every pixel that differs from it plus
    every room box and the robot, so nothing the page draws is ever cut. Returns (png, layout); any problem
    (not a PNG, nothing drawn, no gain) returns the inputs unchanged."""
    import io

    import numpy as np
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(png)).convert("RGBA")
        a = np.asarray(im).astype(int)
        h, w = a.shape[:2]
        corners = [a[0, 0], a[0, -1], a[-1, 0], a[-1, -1]]
        bg = max(corners, key=lambda c: sum(int((c == d).all()) for d in corners))
        diff = (np.abs(a - bg).max(axis=2) > tol)
        if not diff.any():
            return png, layout
        ys, xs = np.where(diff)
        x0, x1, y0, y1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
        for r in layout.get("rooms", []):
            x0, y0 = min(x0, r["x"]), min(y0, r["y"])
            x1, y1 = max(x1, r["x"] + r["w"]), max(y1, r["y"] + r["h"])
        rb = layout.get("robot")
        if rb:
            x0, y0, x1, y1 = min(x0, rb["x"] - 12), min(y0, rb["y"] - 12), max(x1, rb["x"] + 12), max(y1, rb["y"] + 12)
        dk = layout.get("charger")
        if dk:
            x0, y0, x1, y1 = min(x0, dk["x"] - 12), min(y0, dk["y"] - 12), max(x1, dk["x"] + 12), max(y1, dk["y"] + 12)
        x0, y0, x1, y1 = max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad)
        if (x1 - x0) * (y1 - y0) >= 0.9 * w * h:
            return png, layout
        buf = io.BytesIO()
        im.crop((x0, y0, x1, y1)).save(buf, "PNG")
    except Exception:
        return png, layout
    moved = dict(layout, rooms=[dict(r, x=r["x"] - x0, y=r["y"] - y0) for r in layout.get("rooms", [])])
    if layout.get("robot"):
        moved["robot"] = dict(layout["robot"], x=layout["robot"]["x"] - x0, y=layout["robot"]["y"] - y0)
    if layout.get("charger"):
        moved["charger"] = {"x": layout["charger"]["x"] - x0, "y": layout["charger"]["y"] - y0}
    if layout.get("calib"):  # the origin is in image px, so it moves with the crop
        moved["calib"] = dict(layout["calib"], o=[layout["calib"]["o"][0] - x0, layout["calib"]["o"][1] - y0])
    return buf.getvalue(), moved


def sharpen_map(png, min_share=0.004, max_colours=48):
    """The robot's map PNG is a soft upscale. Snap every pixel to the nearest of the picture's main flat colours so room edges are crisp.
    Bad input comes back unchanged: the map must always show."""
    try:
        import io
        import numpy as np
        from PIL import Image
        im = Image.open(io.BytesIO(png)).convert("RGBA")
        px = np.asarray(im, dtype=np.uint8).reshape(-1, 4)
        packed = px.view(np.uint32).reshape(-1)
        uniq, inverse, counts = np.unique(packed, return_inverse=True, return_counts=True)
        keep = counts >= max(2, int(min_share * packed.size))
        if not keep.any() or keep.all():
            return png
        order = np.argsort(counts[keep])[::-1][:max_colours]
        main = uniq[keep][order].view(np.uint8).reshape(-1, 4).astype(np.int32)
        cols = uniq.view(np.uint8).reshape(-1, 4).astype(np.int32)
        nearest = np.empty(len(uniq), dtype=np.int64)
        for start in range(0, len(uniq), 4096):
            d = ((cols[start:start + 4096, None, :] - main[None, :, :]) ** 2).sum(axis=2)
            nearest[start:start + 4096] = d.argmin(axis=1)
        out = main.astype(np.uint8)[nearest][inverse.reshape(-1)].reshape(im.size[1], im.size[0], 4)
        buf = io.BytesIO()
        Image.fromarray(out, "RGBA").save(buf, "PNG", optimize=False)
        return buf.getvalue()
    except Exception:  # noqa: BLE001 - never hide the map over a cosmetic step
        return png


def frequency_sequence(rows):
    """Room ids for the cleaning order, most often cleaned first: Daily, then 2 a week, then 1 a week.

    `rows` is room_table output. Within one frequency a room keeps its current order number (unset ones go last, by
    name), so the change is predictable and a second run changes nothing. Rooms with no id are left out."""
    ranked = sorted((r for r in rows if r.get("id") is not None),
                    key=lambda r: (-int(r.get("weekly") or 1), r.get("order") or 10 ** 6, str(r.get("name"))))
    return [int(r["id"]) for r in ranked]
