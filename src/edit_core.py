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


def preview(attrs, adds, deletes):
    names = {r["id"]: r["name"] for r in rooms_list(attrs)}
    existing = {t["id"]: t for t in _tasks(attrs)}
    errors, warnings, new_tasks, dels = [], [], [], []
    ids = next_ids(attrs, len(adds))
    for tid, a in zip(ids, adds):
        rooms = a.get("rooms") or []
        try:
            if len(set(rooms)) != len(rooms):
                raise ValueError("a room is ticked twice")
            unknown = [r for r in rooms if r not in names]
            if unknown:
                raise ValueError(f"unknown room id {unknown[0]}")
            s = ds.build_task(tid, a.get("time", ""), a.get("days") or [], rooms, _map_id(attrs))
        except (ValueError, TypeError) as e:
            errors.append(f"new task {tid}: {e}")
            continue
        new_tasks.append({"id": tid, "string": s, "days": list(a["days"]), "time": a["time"],
                          "room_names": [names[r] for r in rooms]})
    for d in deletes:
        t = existing.get(d)
        if t is None:
            errors.append(f"task {d} is not on the robot")
            continue
        dels.append({"id": d, "time": t["time"], "days": ds.repeats_to_days(t["repeats"]),
                     "global": t["options"] is None})
    if errors:
        return {"ok": False, "errors": errors, "warnings": warnings, "new_tasks": [], "deletes": []}
    covered = set()
    for tid, t in existing.items():
        if tid not in set(deletes):
            covered.update(ds.repeats_to_days(t["repeats"]))
    for t in new_tasks:
        covered.update(t["days"])
    for day in DISPLAY_DAYS:
        if day not in covered:
            warnings.append(f"{day} would have no tasks")
    return {"ok": True, "errors": [], "warnings": warnings, "new_tasks": new_tasks, "deletes": dels}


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
        adds.append({"days": [day], "time": ds.PLAN_TIME, "rooms": rooms})
    return {"adds": adds, "deletes": sorted(t["id"] for t in _tasks(attrs)), "missing": []}
