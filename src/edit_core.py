"""edit_core: pure editing logic for the DoraDeck editor. Never talks to the robot or Home Assistant.

A draft is two lists: adds (new tasks: days, time, room ids) and deletes (task ids). Editing a task is a
delete plus an add, because the robot has no edit action. preview() validates a draft and shows exactly
what would be sent; nothing here sends anything.
"""
import dreame_sched as ds

DISPLAY_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def rooms_list(attrs):
    out = []
    for lst in (attrs.get("rooms") or {}).values():
        for r in lst or []:
            out.append({"id": int(r["id"]), "name": r["name"]})
    return out


def _tasks(attrs):
    return ds.tasks_from_attribute(attrs.get("schedule"))


def next_ids(attrs, n):
    used = {t["id"] for t in _tasks(attrs)}
    start = max(used | {0}) + 1
    return list(range(start, start + n))


def _map_id(attrs):
    return attrs.get("selected_map_id", 1)


def _build(attrs, names, tid, a, label, keep=None):
    """One task string from a draft entry; `keep` is the existing task whose suction, water and state stay."""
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
    except (ValueError, TypeError) as e:
        return None, f"{label} {tid}: {e}"
    return {"id": tid, "string": s, "days": list(a["days"]), "time": a["time"],
            "room_names": [names[r] for r in rooms],
            "enabled": extra.get("enabled", True)}, None


MAX_TASKS = 10  # the Dreame app refused an 11th task (screenshot 2026-12-05); exact robot cap unconfirmed


def preview(attrs, adds, deletes, edits=()):
    names = {r["id"]: r["name"] for r in rooms_list(attrs)}
    existing = {t["id"]: t for t in _tasks(attrs)}
    errors, warnings, new_tasks, dels, edited = [], [], [], [], []
    ids = next_ids(attrs, len(adds))
    for tid, a in zip(ids, adds):
        built, err = _build(attrs, names, tid, a, "new task")
        (errors.append(err) if err else new_tasks.append(built))
    for a in edits:
        tid = a.get("id")
        if tid not in existing:
            errors.append(f"task {tid} is not on the robot")
        elif tid in set(deletes):
            errors.append(f"task {tid} is both edited and deleted")
        else:
            built, err = _build(attrs, names, tid, a, "edited task", keep=existing[tid])
            (errors.append(err) if err else edited.append(built))
    for d in deletes:
        t = existing.get(d)
        if t is None:
            errors.append(f"task {d} is not on the robot")
            continue
        dels.append({"id": d, "time": t["time"], "days": ds.repeats_to_days(t["repeats"]),
                     "global": t["options"] is None})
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
            covered.update(ds.repeats_to_days(t["repeats"]))
    for t in new_tasks + edited:
        covered.update(t["days"])
    for day in DISPLAY_DAYS:
        if day not in covered:
            warnings.append(f"{day} would have no tasks")
    return {"ok": True, "errors": [], "warnings": warnings, "new_tasks": new_tasks, "edits": edited,
            "deletes": dels}


def plan_edit(attrs):
    """The weekly plan as a draft: 7 adds plus deleting every task now on the robot."""
    by_name = {r["name"]: r["id"] for r in rooms_list(attrs)}
    needed = set(ds.BASE_ROOMS) | {n for ex in ds.WEEK_EXTRAS.values() for n in ex}
    missing = sorted(needed - set(by_name))
    if missing:
        return {"adds": [], "deletes": [], "missing": missing}
    adds = []
    for day in DISPLAY_DAYS:
        rooms = [by_name[n] for n in ds.BASE_ROOMS + ds.WEEK_EXTRAS[day]]
        add = {"days": [day], "time": ds.PLAN_TIME, "rooms": rooms}
        planned = {str(by_name[n]): list(ds.PLAN_SETTINGS[n]) for n in ds.BASE_ROOMS + ds.WEEK_EXTRAS[day] if n in ds.PLAN_SETTINGS}
        if planned:
            add["settings"] = planned
        adds.append(add)
    return {"adds": adds, "deletes": sorted(t["id"] for t in _tasks(attrs)), "missing": []}
