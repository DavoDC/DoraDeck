"""Pure helpers for the Overview: merge Home Assistant state history with the cleaning-history runs, and find the true dock time.

Why: the HA entity can miss whole runs (it recorded none on a day the cloud history sensor lists two) and bounces
unavailable<->docked, which resets last_changed. The cleaning-history sensor is the record of what the robot did,
so its runs override a resting HA state, and "docked since" is the end of the last real activity."""
from datetime import datetime

REST = {"docked", "charging", "charging_completed", "sleeping", "unavailable", "unknown"}
BLIP_SECONDS = 120  # an unavailable segment shorter than this is a connection blip, folded into its neighbour


def _ts(iso):
    return datetime.fromisoformat(iso).timestamp()


def _iso(ts):
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def run_intervals(hist_state):
    """[(start_ts, end_ts)] oldest first from the cleaning history sensor. End is the sensor's own end stamp when it is
    after the start, else start + cleaning minutes; a run with neither is skipped."""
    attrs = (hist_state or {}).get("attributes") or {}
    out = []
    for v in attrs.values():
        if not isinstance(v, dict):
            continue
        s = v.get("timestamp")
        if not isinstance(s, (int, float)) or isinstance(s, bool):
            continue
        e = v.get("multiple_cleaning_time")
        if not isinstance(e, (int, float)) or isinstance(e, bool) or e <= s:
            m = v.get("cleaning_time")
            m = float(m.split()[0]) if isinstance(m, str) and m.split() and m.split()[0].replace(".", "", 1).isdigit() else m
            if not isinstance(m, (int, float)) or isinstance(m, bool) or m <= 0:
                continue
            e = s + m * 60
        out.append((float(s), float(e)))
    return sorted(out)


def _fold_blips(segs):
    out = []
    for g in segs:
        if g["state"] == "unavailable" and g["t"] - g["f"] < BLIP_SECONDS and out:
            out[-1]["t"] = g["t"]  # the neighbour before it covers the blip
        else:
            out.append(dict(g))
    return out


def _join(segs):
    out = []
    for g in sorted(segs, key=lambda x: x["f"]):
        if g["t"] <= g["f"]:
            continue
        if out and out[-1]["state"] == g["state"] and out[-1].get("src") == g.get("src") and g["f"] <= out[-1]["t"] + 1:
            out[-1]["t"] = max(out[-1]["t"], g["t"])
        else:
            out.append(g)
    return out


def merge_activity(view, runs, w0_iso, now_iso):
    """view = probe.activity_view output; runs = run_intervals(). Returns {"segments", "events", "dock_since"} (ISO strings).
    A run paints 'cleaning' (src 'history') over any resting HA state it overlaps; non-resting HA states are kept."""
    w0, now = _ts(w0_iso), _ts(now_iso)
    segs = _fold_blips([{"state": g["state"], "f": _ts(g["from"]), "t": _ts(g["to"])} for g in (view or {}).get("segments", [])])
    for rs, re_ in runs:
        rs, re_ = max(rs, w0), min(re_, now)
        if re_ <= rs:
            continue
        nxt, covered = [], []
        for g in segs:
            if g["t"] <= rs or g["f"] >= re_ or g["state"] not in REST:
                nxt.append(g)
                continue
            if g["f"] < rs:
                nxt.append(dict(g, t=rs))
            if g["t"] > re_:
                nxt.append(dict(g, f=re_))
            covered.append((max(g["f"], rs), min(g["t"], re_)))
        for f, t in covered:
            nxt.append({"state": "cleaning", "f": f, "t": t, "src": "history"})
        pos = rs  # span of the run that no HA segment of any state covers
        for f, t in sorted((max(g["f"], rs), min(g["t"], re_)) for g in segs if g["t"] > rs and g["f"] < re_):
            if f > pos:
                nxt.append({"state": "cleaning", "f": pos, "t": f, "src": "history"})
            pos = max(pos, t)
        if pos < re_:
            nxt.append({"state": "cleaning", "f": pos, "t": re_, "src": "history"})
        segs = nxt
    segs = _join(segs)
    out = [{"state": g["state"], "from": _iso(g["f"]), "to": _iso(g["t"]), **({"src": g["src"]} if g.get("src") else {})} for g in segs]
    events = [{"state": g["state"], "at": g["from"], **({"src": g["src"]} if g.get("src") else {})} for g in reversed(out)]
    return {"segments": out, "events": events, "dock_since": dock_since(segs, runs, now)}


def dock_since(segs, runs, now):
    """ISO time the robot last stopped doing something, when it now rests; None when it is not resting or nothing is known.
    The later of: end of the last non-resting segment, end of the newest finished run (covers runs older than the window)."""
    if not segs or segs[-1]["state"] not in REST:
        return None
    cands = [g["t"] for g in segs if g["state"] not in REST]
    cands += [e for _s, e in runs if e <= now]
    return _iso(max(cands)) if cands else None
