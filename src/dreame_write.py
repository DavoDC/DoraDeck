#!/usr/bin/env python3
"""dreame_write: the ONLY module that can change a robot schedule. DISABLED by default on purpose.

Gates, every one must pass before anything is sent:
  1. config/WRITE_APPROVED exists and lists the exact task string (one per line). The owner creates it.
  2. Exactly one task per call, its id must not already be on the robot.
  3. The current schedule is saved to config/snapshots/ first (the undo record).
  4. The transport must be enabled (ContainerTransport.ENABLED, flipped only after the probe step).
After the send the schedule is read back and compared; a mismatch is reported, never hidden.
doradeck_web (the data layer) never imports this module (a test enforces that).
"""
import http.client
import inspect
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
from datetime import datetime
from pathlib import Path

import dreame_sched as ds

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flash when run windowless
APPROVAL_FILE = ds.REPO_ROOT / "config" / "WRITE_APPROVED"
SNAPSHOT_DIR = ds.REPO_ROOT / "config" / "snapshots"


KEEP_SNAPSHOTS = 200  # newest files kept per pattern in the snapshot dir; older ones are pruned after each write


def _snapshot_stamp():
    """Sortable and unique per write: microseconds keep two writes in one second from overwriting each other."""
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def _prune(snap, pattern):
    """Delete all but the newest KEEP_SNAPSHOTS files matching pattern, by mtime (names break ties).

    Names are local time, so a DST fall-back can make the name order disagree with the real write order."""
    dated = []
    for p in Path(snap).glob(pattern):
        try:
            dated.append((p.stat().st_mtime, p.name, p))
        except OSError:
            continue  # deleted between glob and stat: already gone, so nothing to prune and no error on the save path
    dated.sort(key=lambda t: (t[0], t[1]))
    for _, _, old in dated[:-KEEP_SNAPSHOTS]:
        try:
            old.unlink()
        except OSError:
            pass  # a file we cannot delete is kept; the next write tries again


class WriteRefused(Exception):
    """A gate said no. Nothing was sent."""
    detail = ""  # the technical text for the log; str(e) is what a person reads
    sent = None  # False only where the refusal came before any send (the caller may re-arm the plan); None = not proven


class WriteUnknown(WriteRefused):
    """A write timed out: it may or may not have reached the robot. Still a WriteRefused for callers, with the same delete detail."""


def _snapshot_refusal(e):
    """The safety snapshot could not be written: refused before any send, so the same plan may be retried."""
    err = WriteRefused("Could not save the safety snapshot, nothing was sent to the robot.")  # no path in the answer
    err.detail = f"snapshot not written: {type(e).__name__}: {e}"
    err.sent = False
    return err


REPLY_CAP = 2000  # longest HA reply kept from an HTTP error body (the log cuts shorter)


def _http_reply(e):
    """The decoded reply body of an HTTP error, capped to REPLY_CAP chars. Never raises: "" when there is no body."""
    try:
        return e.read().decode("utf-8", "replace")[:REPLY_CAP]
    except Exception:
        return ""


UNKNOWN_RESULT_MSG = ("Dora did not confirm the change in time, so the result is unknown: it may or may not have reached "
                      "the robot. Reload DoraDeck to see what Dora has now before you review again.")


def _is_timeout(e):
    return isinstance(e, (TimeoutError, subprocess.TimeoutExpired))


UNSENT_ERRORS = (ConnectionRefusedError, socket.gaierror, ssl.SSLCertVerificationError, http.client.InvalidURL)  # raised before any byte left the machine


def _ha_no_reply(e):
    """The one rule for a direct Home Assistant call: True when its result is unknown, False when nothing was sent.
    True: a timeout, a lost connection, a URLError wrapping either, a garbled or cut-off HTTP reply (http.client errors),
    a TLS failure after connecting (ssl.SSLError), or a proxy's 502/503/504. Each may still have applied the change.
    False: a refused connection, a name that does not resolve, a certificate that fails to verify (bare or inside a
    URLError), or a malformed configured URL (http.client.InvalidURL), since nothing was sent. Any other HTTP reply (400, 401, 404 and so on) is Home Assistant refusing it, so it is False."""
    if isinstance(e, urllib.error.HTTPError):
        return e.code in (502, 503, 504)
    if isinstance(e, urllib.error.URLError):
        return not isinstance(e.reason, UNSENT_ERRORS)
    if isinstance(e, UNSENT_ERRORS):  # checked before ConnectionError and SSLError, which both also match these
        return False
    if isinstance(e, (http.client.HTTPException, ssl.SSLError)):
        return True
    return isinstance(e, (TimeoutError, ConnectionError))


def _describe(e):
    """str(e), except a timeout: a TimeoutExpired's argv holds the whole container script, so only the limit is kept."""
    if isinstance(e, subprocess.TimeoutExpired):
        return f"timed out after {e.timeout}s"
    return str(e)


def friendly(e):
    """Plain-language reason for a failed send. Technical text goes to the log, never the popup."""
    if _is_timeout(e):  # a timeout means the write may have landed: never "nothing was written"
        return UNKNOWN_RESULT_MSG
    s = (str(e) + " " + type(e).__name__).lower()
    if "connect failed" in s or "cloud" in s or "unreachable" in s:
        why = "DoraDeck could not reach Dora through the Dreame cloud. Check that Dora is online in the Dreame app."
    elif "docker" in s or "filenotfound" in s:
        why = "DoraDeck could not run its helper inside Home Assistant. Check that Docker and Home Assistant are running."
    elif "set_property" in s:
        why = "Dora did not accept the change."
    elif "empty value" in s:
        why = "DoraDeck's helper did not receive the schedule to send."
    else:
        why = "Something went wrong while sending."
    return why + " As far as DoraDeck can tell nothing was written, and a copy of the schedule is saved. Review changes and try again, or see the log for details."


def _check_task(task):
    if ";" in task or task.count("-") < 8 or ":" not in task:
        raise WriteRefused("exactly one well-formed task string is needed (one task per call)")
    if not ds.parse_schedule(task):
        raise WriteRefused("task string does not parse as one task")
    t = ds.parse_schedule(task)[0]
    if t["water"] != 0:
        raise WriteRefused("Dora is vacuum only here: a mop or water setting is never sent, so nothing was written.")
    return t


def merge(existing_raw, new_task):
    """The full schedule value after adding one task. Refuses a duplicate id."""
    t = _check_task(new_task)
    for old in ds.parse_schedule(existing_raw):
        if old["id"] == t["id"]:
            raise WriteRefused(f"id {t['id']} is already on the robot")
    return f"{existing_raw};{new_task}" if existing_raw else new_task


def _approved(task, approval_file):
    p = Path(approval_file)
    if not p.exists():
        raise WriteRefused(f"no approval file at {p}; the owner must create it with the task string")
    lines = {ln.strip() for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()}
    if task not in lines:
        raise WriteRefused("this task string is not in the approval file")


def apply_task(task, existing_raw, transport, approval_file=APPROVAL_FILE, snapshot_dir=SNAPSHOT_DIR):
    _check_task(task)
    _approved(task, approval_file)
    merged = merge(existing_raw, task)
    snap = Path(snapshot_dir)
    try:
        snap.mkdir(parents=True, exist_ok=True)
        (snap / f"snapshot-{_snapshot_stamp()}.txt").write_text(existing_raw + "\n", encoding="utf-8")
    except OSError as e:  # full disk, permissions: refuse before any send
        raise _snapshot_refusal(e) from e
    _prune(snap, "snapshot-*.txt")
    transport.send(merged)
    after = transport.read()
    return {"sent": merged, "verified": after == merged, "read_back": after}


def _norm(raw):
    """Order-free view of a schedule value: {id: the stored piece, byte for byte}. A piece the parser rejects is skipped."""
    out = {}
    for piece in (raw or "").split(";"):
        for t in ds.parse_schedule(piece):
            out[t["id"]] = piece  # untouched tasks go back exactly as stored (states 2 and 3 are not rewritten)
    return out


def _send_failure(e, delete_mode, delete_ids, current):
    """The WriteRefused for a send that failed after the snapshot. Deletes that may have run keep their raw strings in .detail.
    A timeout (WriteUnknown) keeps the unknown wording; every other failure keeps its own message."""
    unknown = isinstance(e, WriteUnknown)
    cause = e.detail if unknown else _describe(e)
    known = getattr(e, "deleted", None)  # the container's own list of what it deleted before failing
    gone = [d for d in delete_ids if d in known] if known is not None else None
    if delete_mode == "action" and delete_ids and gone != []:  # deletes may have run: never claim nothing was written
        if gone is not None:
            names = ", ".join(str(d) for d in gone)
            message = ("Something went wrong part way through. These tasks were already deleted from Dora "
                       f"(task {names}). Reload DoraDeck to see what Dora has now, then review and try again.")
            raws = "; ".join(current[d] for d in gone)
            what = "Tasks deleted"
        else:
            names = ", ".join(str(d) for d in delete_ids)
            message = ("Something went wrong part way through. Some of the tasks you chose to delete may already be "
                       f"deleted from Dora (task {names}). Reload DoraDeck to see what Dora has now, then review and try again.")
            raws = "; ".join(current[d] for d in delete_ids)
            what = "Tasks that may be deleted"
        err = WriteUnknown(UNKNOWN_RESULT_MSG) if unknown else WriteRefused(message)
        err.detail = f"send failed after the snapshot: {type(e).__name__}: {cause}. {what}, raw strings to re-enter if needed: {raws}"
    else:
        err = WriteUnknown(UNKNOWN_RESULT_MSG) if unknown else WriteRefused(friendly(e))
        err.detail = f"send failed after the snapshot: {type(e).__name__}: {cause}"
    return err


def apply_changes(new_tasks, delete_ids, existing_raw, transport, snapshot_dir=SNAPSHOT_DIR,
                  replace_tasks=(), delete_mode="omit"):
    """Add, edit in place (same id) and delete tasks in one reviewed batch (the UI click is the approval).

    The robot schedule is one whole-list value, so an edit is a replaced entry and, in "omit" mode, a
    delete is a missing entry: one write, no delete action. "action" mode calls transport.delete per id
    instead (its parameter id is unverified). Validate, snapshot, send, read back and compare.
    Stops at the first failure and says it happened after the snapshot (the undo record).
    """
    if not new_tasks and not delete_ids and not replace_tasks:
        raise WriteRefused("nothing to change")
    if delete_mode not in ("omit", "action"):
        raise WriteRefused(f"unknown delete mode {delete_mode!r}")
    current = _norm(existing_raw)
    for d in delete_ids:
        if d not in current:
            raise WriteRefused(f"task {d} is not on the robot")
    final = dict(current)
    for task in replace_tasks:
        t = _check_task(task)
        if t["id"] not in current:
            raise WriteRefused(f"task {t['id']} is not on the robot, so it cannot be replaced")
        final[t["id"]] = _raw(t)
    for task in new_tasks:
        t = _check_task(task)
        if t["id"] in final:
            raise WriteRefused(f"id {t['id']} is already on the robot")
        final[t["id"]] = _raw(t)
    for d in delete_ids:
        final.pop(d, None)
    if delete_mode == "omit" and not final:
        raise WriteRefused("this would omit every task; delete the last task in the app instead")
    value = ";".join(final.values())
    snap = Path(snapshot_dir)
    try:
        snap.mkdir(parents=True, exist_ok=True)
        (snap / f"snapshot-{_snapshot_stamp()}.txt").write_text(existing_raw + "\n", encoding="utf-8")
    except OSError as e:  # full disk, permissions: refuse before any send, so the caller gets a reply
        raise _snapshot_refusal(e) from e
    _prune(snap, "snapshot-*.txt")
    after = None
    failure = None  # the send's error, raised once the except block has ended
    synced = False  # True once the one sync call ran: it already wrote, so it is never followed by a resend
    try:
        if delete_mode == "action" and hasattr(transport, "sync"):  # one login does delete, write and read-back
            synced = True
            sync_value = value if (new_tasks or replace_tasks) else None
            if "expect" in inspect.signature(transport.sync).parameters:
                after = transport.sync(delete_ids, sync_value, expect=existing_raw)
            else:
                after = transport.sync(delete_ids, sync_value)
        elif delete_mode == "action":  # live 2026-12-06: the robot ignores omitted tasks, so delete first (frees slots under the 10 cap)
            if delete_ids and hasattr(transport, "delete_many"):  # one login for all deletes (each login is several seconds)
                transport.delete_many(delete_ids)
            else:
                for d in delete_ids:
                    transport.delete(d)
        if not synced and after is None and (new_tasks or replace_tasks or delete_mode == "omit"):
            transport.send(value)
    except Exception as e:  # report where it stopped; the snapshot is the way back
        if isinstance(e, WriteRefused) and not isinstance(e, WriteUnknown):  # a gate inside the transport (stale list): it already says exactly what happened
            raise
        err = _send_failure(e, delete_mode, delete_ids, current)
        # raised after the except block: a timeout's own argv (the script) must not sit in the implicit context chain
        err.__cause__ = None if (_is_timeout(e) or isinstance(e, WriteUnknown)) else e
        failure = err
    if failure is not None:
        raise failure
    expected = dict(final)
    unknown = False
    if after is None and synced:  # the sync wrote but gave no read-back: unverified, and not resent or re-read
        return {"verified": False, "verified_unknown": True, "read_back": None, "expected": sorted(expected), "sent": value,
                "missing": [], "unexpected": [], "changed": []}
    if after is None:
        if hasattr(transport, "read_with_source"):
            after, source = transport.read_with_source()  # this read's own label, even with a concurrent read
        else:
            after = transport.read()
            source = getattr(transport, "last_read_source", None)
        unknown = source == "ha"  # the HA attribute lags: a match there proves nothing
    got = _norm(after)
    return {"verified": got == expected, "verified_unknown": unknown, "read_back": after, "expected": sorted(expected), "sent": value,
            "missing": sorted(set(expected) - set(got)), "unexpected": sorted(set(got) - set(expected)),
            "changed": sorted(i for i in expected if i in got and got[i] != expected[i])}


SEQUENCE_SERVICE = "/api/services/dreame_vacuum/vacuum_set_cleaning_sequence"  # Tasshack docs: an empty list turns the custom order off


def set_cleaning_sequence(settings, ids, previous, snapshot_dir=SNAPSHOT_DIR, post=None):
    """Set the custom room cleaning order (the numbered badges on the map): room ids, first to last. [] turns it off.

    One Home Assistant service call. `previous` is {room id: order} as read from the map; it is saved first as the undo
    record. `post(path, body)` is injectable for tests. The service name is from the integration docs; the empty list was
    seen to work on this install, a non-empty list is unverified until the first real use.
    """
    import json
    import urllib.request
    try:  # checked before the snapshot, so a bad id writes no undo record and sends nothing
        room_ids = [int(i) for i in ids]
    except (TypeError, ValueError) as e:
        raise WriteRefused("The cleaning order needs room numbers, so nothing was changed or sent.") from e
    snap = Path(snapshot_dir)
    try:
        snap.mkdir(parents=True, exist_ok=True)
        (snap / f"order-{_snapshot_stamp()}.json").write_text(json.dumps(previous, sort_keys=True) + "\n", encoding="utf-8")
    except OSError as e:  # nothing sent yet: refuse so the caller may retry
        raise _snapshot_refusal(e) from e
    _prune(snap, "order-*.json")
    body = {"entity_id": settings["entity"], "cleaning_sequence": room_ids}

    def real_post(path, payload):
        req = urllib.request.Request(settings["url"] + path, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Authorization": "Bearer " + settings["token"], "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status
    try:
        (post or real_post)(SEQUENCE_SERVICE, body)
    except Exception as e:
        # an HTTP error reply means Home Assistant refused it; a no-reply error may still have applied it (_ha_no_reply)
        if _ha_no_reply(e):
            err = WriteRefused("Home Assistant did not confirm the change, so the result is unknown. Check the robot, "
                               "or reload DoraDeck to see what Dora has now.")
        else:
            err = WriteRefused("Home Assistant did not accept the change. Nothing was changed; see the log for details.")
        err.detail = f"cleaning order change failed after the snapshot: {type(e).__name__}: {e}"
        raise err from e
    return {"cleared": not room_ids, "order": room_ids}


ROOM_SERVICE = "/api/services/dreame_vacuum/vacuum_set_custom_cleaning"  # fields seen via GET /api/services on this install


BUSY_STATES = frozenset({"cleaning", "returning", "segment_cleaning", "zone_cleaning", "spot_cleaning"})


def robot_busy(state):
    """True while the vacuum is moving or cleaning (an HA state string, matched without case or padding). Anything that is not a string is not busy."""
    if not isinstance(state, str):
        return False
    return state.strip().lower() in BUSY_STATES


def set_room_cleaning(settings, room_id, suction=None, cycles=None, post=None, cleaning_mode=None, robot_state=None):
    """Set one room's suction (0-3) and cleaning passes (1-3) ON THE ROBOT, so the Dreame app shows the same values.

    One Home Assistant service call; only the values given are sent. `post(path, body)` is injectable for tests.
    cleaning_mode is sent only when it is an int in the settings' allowed_cleaning_modes (names mapped to numbers;
    a settings dict without the key means vacuum only). Any other mode is refused before any post,
    and a mode is never sent with a guessed suction or passes (the service needs both, so the caller passes the room's own).
    robot_state is the vacuum's current HA state; while the robot is busy the write is refused before any post."""
    import json
    import urllib.request
    from dreame_sched import CLEANING_MODE_NUMBERS, DEFAULT_ALLOWED_MODES
    if robot_busy(robot_state):
        raise WriteRefused("Dora is cleaning right now, so the setting was not sent. Try again when she is docked.")
    if cleaning_mode is not None:
        modes = settings.get("allowed_cleaning_modes", DEFAULT_ALLOWED_MODES)  # a missing key means vacuum only
        if not isinstance(modes, list) or not all(isinstance(m, str) and m in CLEANING_MODE_NUMBERS for m in modes):
            raise WriteRefused("the allowed cleaning modes setting is not valid, so the mode was not sent")
        allowed = {CLEANING_MODE_NUMBERS[m] for m in modes}
        if not (isinstance(cleaning_mode, int) and not isinstance(cleaning_mode, bool) and cleaning_mode in allowed):
            raise WriteRefused("DoraDeck only moves rooms toward Vac.")
        if suction is None or cycles is None:
            raise WriteRefused("Current suction and passes are unknown, so the mode was not sent.")
    if suction is None and cycles is None:
        return {"sent": False}
    # the service requires suction_level AND repeats on every call (HTTP 400 otherwise), so fill the missing one
    body = {"entity_id": settings["entity"], "segment_id": [int(room_id)],
            "suction_level": [int(1 if suction is None else suction)],
            "repeats": [int(1 if cycles is None else cycles)]}
    if cleaning_mode is not None:
        body["cleaning_mode"] = [int(cleaning_mode)]

    def real_post(path, payload):
        req = urllib.request.Request(settings["url"] + path, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Authorization": "Bearer " + settings["token"], "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status
    try:
        status = (post or real_post)(ROOM_SERVICE, body)
    except Exception as e:
        resp = _http_reply(e)[:300]  # HA's reply text, for the log only
        if _ha_no_reply(e):
            err = WriteUnknown("Saved in DoraDeck, but Dora did not confirm the change in time, so the result is unknown. "
                               "Check the robot before you retry.")
        elif getattr(e, "code", None) == 500:  # HA 500 = the integration has no saved settings for the room (KeyError in set_segment_suction_level, 2026-12-06)
            err = WriteRefused("Saved in DoraDeck, but Dora has no stored settings for this room yet. Open the room once in the Dreame app, then try again.")
        else:
            err = WriteRefused("Saved in DoraDeck, but the robot did not accept it. See the log for details.")
        err.detail = f"room cleaning change failed: {type(e).__name__}: {e} | http: {getattr(e, 'code', None)} | reply: {resp or 'none'} | sent: {body}"
        raise err from e
    return {"sent": True, "status": status, "body": body}


SELECT_MAP_SERVICE = "/api/services/dreame_vacuum/vacuum_select_map"  # fields: map_id (positive int), from services.yaml


def select_map(settings, map_id, post=None):
    """Switch the robot to another saved floor (one Home Assistant service call, nothing is cleaned or edited).

    map_id is the floor camera's own `map_id` attribute, which is NOT its _map_<n> suffix (for example 13 on one install)."""
    import json
    import urllib.request
    if isinstance(map_id, bool) or not isinstance(map_id, int) or map_id < 1:
        raise WriteRefused("That floor has no map id, so Dora was not switched.")
    body = {"entity_id": settings["entity"], "map_id": map_id}

    def real_post(path, payload):
        req = urllib.request.Request(settings["url"] + path, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Authorization": "Bearer " + settings["token"], "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    try:
        status = (post or real_post)(SELECT_MAP_SERVICE, body)
    except Exception as e:
        resp = _http_reply(e)[:300]
        if _ha_no_reply(e):
            err = WriteUnknown("Dora did not confirm the floor switch in time, so the result is unknown; check the robot before you retry.")
        else:
            err = WriteRefused("Dora did not switch floors. Make sure she is docked and not mapping, then try again.")
        err.detail = f"floor switch failed: {type(e).__name__}: {e} | http: {getattr(e, 'code', None)} | reply: {resp or 'none'} | sent: {body}"
        raise err from e
    return {"sent": True, "status": status, "body": body}


CLEAN_SEGMENT_SERVICE = "/api/services/dreame_vacuum/vacuum_clean_segment"  # field: segments (required list of room ids); repeats, suction_level, water_volume optional (services.yaml, read live 2026-12-13)
MAX_START_ROOMS = 30


def clean_segments(settings, ids, post=None):
    """Start the robot cleaning the given rooms (ONE Home Assistant service call). Only room ids: repeats and suction are left out
    on purpose so each room uses the settings stored on the robot, the ones the Map tab edits (unverified: not yet run live)."""
    import json
    import urllib.request
    if (not isinstance(ids, list) or not 1 <= len(ids) <= MAX_START_ROOMS or len(set(ids)) != len(ids)
            or any(isinstance(i, bool) or not isinstance(i, int) or i < 1 for i in ids)):
        raise WriteRefused("Pick one or more rooms first. Nothing was started.")
    body = {"entity_id": settings["entity"], "segments": list(ids)}

    def real_post(path, payload):
        req = urllib.request.Request(settings["url"] + path, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Authorization": "Bearer " + settings["token"], "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    try:
        status = (post or real_post)(CLEAN_SEGMENT_SERVICE, body)
    except Exception as e:
        resp = _http_reply(e)[:300]
        if _ha_no_reply(e):
            err = WriteUnknown("Dora did not confirm the start in time, so the result is unknown; check the robot before you retry.")
        else:
            err = WriteRefused("Dora did not start. Check she is docked and not in an error, then try again.")
        err.detail = f"start clean failed: {type(e).__name__}: {e} | http: {getattr(e, 'code', None)} | reply: {resp or 'none'} | sent: {body}"
        raise err from e
    return {"sent": True, "status": status, "body": body}


DOCKED_STATES = ("docked", "charging", "sleeping", "charging_completed")
# action -> (Home Assistant service path, robot states it fits, plain label, failure text). Standard vacuum services: the integration
# does the robot talking, DoraDeck makes ONE call per click and never polls (observed shape, unverified live).
ROBOT_ACTIONS = {
    "dock": ("/api/services/vacuum/return_to_base", ("cleaning", "paused", "idle", "error", "returning"), "Send Dora back to the dock",
             "Dora did not head to the dock. Try again, or use the Dreame app."),
    "locate": ("/api/services/vacuum/locate", None, "Make Dora beep so you can find her",
               "Dora did not respond. Check Home Assistant can reach her."),
    "pause": ("/api/services/vacuum/pause", ("cleaning",), "Pause the clean (resume later in the Dreame app or Home Assistant)",
              "Dora did not pause. Try again, or use the Dreame app."),
    "stop": ("/api/services/vacuum/stop", ("cleaning", "paused", "returning", "idle", "error"), "Stop the clean for good",
             "Dora did not stop. Try again, or use the Dreame app."),
}


def robot_action(settings, action, post=None):
    """Dock, locate, pause or stop: ONE Home Assistant service call with only the entity id."""
    import json
    import urllib.request
    if action not in ROBOT_ACTIONS:
        raise WriteRefused("That action is not available. Nothing was sent.")
    path, _fits, _label, failure = ROBOT_ACTIONS[action]
    body = {"entity_id": settings["entity"]}

    def real_post(p, payload):
        req = urllib.request.Request(settings["url"] + p, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Authorization": "Bearer " + settings["token"], "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    try:
        status = (post or real_post)(path, body)
    except Exception as e:
        if _ha_no_reply(e):
            err = WriteUnknown("Dora did not confirm the command in time, so the result is unknown; check the robot before you retry.")
        else:
            err = WriteRefused(failure)
        err.detail = f"{action} failed: {type(e).__name__}: {e} | http: {getattr(e, 'code', None)} | reply: {_http_reply(e)[:300] or 'none'} | sent: {body}"
        raise err from e
    return {"sent": True, "status": status, "body": body}


def clear_cleaning_order(settings, previous, snapshot_dir=SNAPSHOT_DIR, post=None):
    """Turn the custom room cleaning order off (an empty list)."""
    return set_cleaning_sequence(settings, [], previous, snapshot_dir=snapshot_dir, post=post)


class RobotScriptError(RuntimeError):
    """The container script exited non-zero. `deleted` is the id list it printed before failing, or None when unknown."""
    deleted = None
    stdout = ""  # the script's whole stdout, for markers that the short message would cut off


def _deleted_from(stdout):
    """The ids from the script's {"deleted": [...]} line (the last one wins); None when there is none."""
    import json
    found = None
    for line in (stdout or "").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and isinstance(d.get("deleted"), list):
            try:
                found = [int(x) for x in d["deleted"]]
            except (TypeError, ValueError):
                found = None
    return found


class ContainerTransport:
    """Runs scripts/ha_container_write.py inside the HA container (it holds the Dreame login).

    Flipping ENABLED is a reviewed code change, not a runtime switch. The probe passed on 2026-12-05.
    """
    ENABLED = True  # flipped 2026-12-05 on the owner's explicit OK after the read-only probe passed
    CONTAINER = "homeassistant"
    SCRIPT = ds.REPO_ROOT / "scripts" / "ha_container_write.py"
    last_read_source = None  # "robot" or "ha": where the last read() got its value (shared; see read_with_source)
    _source_lock = threading.Lock()  # guards the shared attribute assignment in read()

    def _run(self, mode, value=None):
        if not self.ENABLED:
            raise WriteRefused("transport is disabled: probe it and get the owner's OK first")
        # The script text rides in the -c argument: one docker call, no copy or temp file to remove.
        # stdin stays free for the value (-i keeps it open).
        script = self.SCRIPT.read_text(encoding="utf-8")
        cmd = ["docker", "exec", "-i", self.CONTAINER, "python", "-I", "-c", script, mode]
        timed_out = None
        try:
            done = subprocess.run(cmd, input=value, text=True, capture_output=True, timeout=60,
                                  creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired as e:  # its argv holds the whole script: keep only the limit
            timed_out = e.timeout
        if timed_out is not None:
            if mode == "read":  # a read changes nothing: a plain timeout, so read_with_source falls back to Home Assistant
                raise TimeoutError(f"robot read timed out after {timed_out}s")
            err = WriteUnknown(UNKNOWN_RESULT_MSG)  # the write may have landed: unknown, and raised outside the except block
            err.detail = f"robot script timed out after {timed_out}s (mode {mode}): the result is unknown"
            raise err
        if done.returncode != 0:  # surface the script's own words, not just "exit status 1"
            said = ((done.stdout or "") + (done.stderr or "")).strip().splitlines()
            err = RobotScriptError("robot script exit %s: %s" % (done.returncode, " | ".join(said[-3:])[-400:]))
            err.deleted = _deleted_from(done.stdout)
            err.stdout = done.stdout or ""  # the whole output, so a marker is found however much noise follows it
            raise err
        return done.stdout

    def send(self, value):
        self._run("write", value)

    def delete(self, task_id):
        self._run("delete", str(int(task_id)))

    def delete_many(self, task_ids):
        self._run("delete", "\n".join(str(int(t)) for t in task_ids))

    STALE_MSG = "Dora's schedule changed since you reviewed it. Nothing was deleted or written. Reload and review again."

    @staticmethod
    def _parse_sync(out):
        """The read-back from the script's last line; a stale-list refusal becomes WriteRefused."""
        import json
        last = json.loads(out.strip().splitlines()[-1])
        if last.get("refused") == "changed":
            raise WriteRefused(ContainerTransport.STALE_MSG)
        return last["read"]

    def sync(self, delete_ids, value, expect=None):
        """Deletes, the whole-list write and the read-back in ONE container call (one cloud login instead of three).

        `expect` is the raw schedule the user reviewed; the script refuses, before any delete, if the live list differs."""
        import json
        job = {"delete": [int(t) for t in delete_ids], "write": value}
        if expect is not None:
            job["expect"] = expect
        try:
            out = self._run("sync", json.dumps(job))
        except RobotScriptError as e:
            if "read-back has no value" in (e.stdout or ""):  # the whole output, not just its last lines
                if value is None:  # delete-only job: no schedule was sent, only the deletes ran
                    gone = e.deleted if e.deleted is not None else list(delete_ids)
                    err = WriteRefused(ContainerTransport.UNVERIFIED_DELETE_MSG.format(
                        ", ".join(str(i) for i in gone)))
                else:  # the script exits 1 here only after set_property was accepted, so the write went out
                    err = WriteRefused(ContainerTransport.UNVERIFIED_MSG)
                err.detail = str(e)
                err.sent = True
                raise err from e
            raise
        return self._parse_sync(out)

    UNVERIFIED_MSG = ("Dora's schedule was sent, but the robot did not show it back, so DoraDeck cannot confirm "
                      "the change. Reload DoraDeck to see what Dora has now before you review again.")
    UNVERIFIED_DELETE_MSG = ("The delete of task {} was sent, but the robot did not show the schedule back, so DoraDeck "
                             "cannot confirm it. Reload DoraDeck to see what Dora has now before you review again.")

    def read(self):
        """Ground truth: the robot's own stored value (read-only), not the HA attribute, which lags the robot.

        Also keeps the source in last_read_source for old callers. That attribute is shared by concurrent reads,
        so a caller that needs its own label uses read_with_source()."""
        raw, source = self.read_with_source()
        with self._source_lock:
            self.last_read_source = source
        return raw

    def read_with_source(self):
        """(raw, source): source is "robot" or "ha" for this call alone."""
        import json
        try:
            raw = json.loads(self._run("read"))[0]["value"]
            return raw, "robot"
        except (RuntimeError, OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as e:
            sys.stderr.write(f"{time.strftime('%H:%M:%S')} robot read failed, falling back to the Home Assistant "
                             f"attribute (it lags the robot): {type(e).__name__}: {str(e)[:200]}\n")
            settings = ds.load_settings()
            attrs = ds.ha_get("/api/states/" + settings["entity"], settings).get("attributes", {})
            return ";".join(_raw(t) for t in ds.tasks_from_attribute(attrs.get("schedule"))), "ha"


def _raw(t):
    mask = t["repeats"]
    opts = ",".join(t["options"]) if t["options"] else "0"
    return f'{t["id"]}-{1 if t["enabled"] else 0}-{t["time"]}-{mask}-{0 if t["once"] else 1}-{t["map_id"]}-{t["suction"]}-{t["water"]}-{opts}'


def main(argv):
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
