#!/usr/bin/env python3
"""Runs INSIDE the Home Assistant container (python -I). probe and read verified live 2026-12-05; delete returned correctly live 2026-12-06 (the task id must be a string). Writes stay a supervised test (see the README Status).

Modes:
  probe   read-only: prints which Dreame config entry keys exist (names only, never values),
          and whether the integration's protocol class and its set_property method import.
  read    read-only: prints the raw stored schedule property (siid 8 piid 2).
  write   reads the full new schedule value from stdin and sets siid 8 piid 2 once.
  delete  reads one task id from stdin and calls the delete action (siid 8 aiid 1). The task id goes in piid 3
          as a string; this was observed live.
Credentials come from HA's own stored config entry and are never printed.
"""
import json
import sys

sys.path.insert(0, "/config/custom_components")

ENTRIES = "/config/.storage/core.config_entries"


def entry_data():
    with open(ENTRIES, encoding="utf-8") as f:
        for e in json.load(f)["data"]["entries"]:
            if e.get("domain") == "dreame_vacuum":
                return e["data"]
    raise SystemExit("no dreame_vacuum config entry found")


def make_protocol(data):
    from dreame_vacuum.dreame.protocol import DreameVacuumProtocol
    # Same arguments the integration's own coordinator uses: LAN host and token, cloud NOT preferred.
    return DreameVacuumProtocol(
        ip=data.get("host"), token=data.get("token"),
        username=data.get("username"), password=data.get("password"), country=data.get("country"),
        prefer_cloud=False, account_type=data.get("account_type", "mi"),
        device_id=data.get("did"), auth_key=data.get("auth_key"))


def connect_ready(proto):
    """Log in, then connect, as the integration does: connect() alone returns None before a login,
    leaves the regional host unset and every request 404s. Raises if the connection is not ready."""
    cloud = getattr(proto, "cloud", None)
    if cloud is not None and not getattr(cloud, "logged_in", False):
        cloud.login()
    if not proto.connect():
        raise SystemExit("connect failed: robot or cloud not reachable, nothing sent")


def schedule_dict(raw):
    """{id: task string} from a raw schedule value; id is the text before the first '-', empty parts ignored."""
    out = {}
    for part in (raw or "").split(";"):
        part = part.strip()
        if part:
            out[part.split("-", 1)[0]] = part
    return out


def schedules_match(a, b):
    """True when two raw schedule values hold the same tasks (order-free, per task string)."""
    return schedule_dict(a) == schedule_dict(b)


def main(argv):
    mode = argv[1] if len(argv) > 1 else "probe"
    data = entry_data()
    if mode == "probe":
        print("entry keys:", ", ".join(sorted(data)))
        proto = make_protocol(data)
        print("protocol class ok, has set_property:", hasattr(proto, "set_property"),
              "has connect:", hasattr(proto, "connect"))
        return 0
    if mode == "read":  # read-only: prints the raw stored schedule value (no credentials)
        proto = make_protocol(data)
        connect_ready(proto)
        did = str(proto.cloud.device_id) if getattr(proto, "dreame_cloud", False) else "8.2"
        res = proto.get_properties([{"did": did, "siid": 8, "piid": 2}])
        print(json.dumps(res))
        return 0
    if mode == "check":  # dry run: stdin, login, connect and a live read; builds the write call but never sends it
        value = sys.stdin.read().strip()
        if not value:
            raise SystemExit("empty value refused")
        proto = make_protocol(data)
        connect_ready(proto)
        did = str(proto.cloud.device_id) if getattr(proto, "dreame_cloud", False) else "8.2"
        live = proto.get_properties([{"did": did, "siid": 8, "piid": 2}])
        print("check ok: received", len(value), "chars,", value.count(";") + 1, "tasks; live read code:",
              live[0].get("code") if live else None, "; would call set_property(8, 2, <value>) and NOT sent")
        return 0
    if mode == "write":
        value = sys.stdin.read().strip()
        if not value:
            raise SystemExit("empty value refused")
        proto = make_protocol(data)
        connect_ready(proto)
        try:
            result = proto.set_property(8, 2, value)
        except Exception as ex:  # say what failed instead of a bare traceback
            print("set_property raised:", type(ex).__name__, str(ex)[:200])
            return 1
        print("set_property returned:", json.dumps(result)[:300])
        return 0 if result else 1
    if mode == "delete":  # one task id per stdin line, one login for all of them; stops at the first refusal
        ids = [int(x) for x in sys.stdin.read().split()]
        proto = make_protocol(data)
        connect_ready(proto)
        for task_id in ids:
            # the id MUST be a string: an int returns code 0 but deletes nothing (live 2026-12-06).
            result = proto.action(8, 1, [{"piid": 3, "value": str(task_id)}]) if hasattr(proto, "action") else None
            print("delete", task_id, "returned:", json.dumps(result)[:300])
            code = result.get("code") if isinstance(result, dict) else None
            if code is None and isinstance(result, dict) and isinstance(result.get("result"), dict):
                code = result["result"].get("code")
            if code != 0:
                return 1
        return 0
    if mode == "sync":  # stdin JSON {"delete": [ids], "write": value or null}: one login, deletes, write, read-back
        job = json.loads(sys.stdin.read())
        proto = make_protocol(data)
        connect_ready(proto)
        did = str(proto.cloud.device_id) if getattr(proto, "dreame_cloud", False) else "8.2"
        if job.get("expect") is not None:  # stale-list guard: the live list must still be what the user reviewed
            live = proto.get_properties([{"did": did, "siid": 8, "piid": 2}])
            live_value = live[0].get("value") if live else None
            if not schedules_match(job["expect"], live_value):
                print(json.dumps({"refused": "changed", "read": live_value}))
                return 0
        deleted = []
        for task_id in job.get("delete") or []:
            result = proto.action(8, 1, [{"piid": 3, "value": str(task_id)}]) if hasattr(proto, "action") else None
            code = result.get("code") if isinstance(result, dict) else None
            if code is None and isinstance(result, dict) and isinstance(result.get("result"), dict):
                code = result["result"].get("code")
            if code != 0:
                print("delete", task_id, "refused:", json.dumps(result)[:300])
                print(json.dumps({"deleted": deleted}))
                return 1
            deleted.append(task_id)
        if job.get("write"):
            try:
                result = proto.set_property(8, 2, job["write"])
            except Exception as ex:
                print("set_property raised:", type(ex).__name__, str(ex)[:200])
                print(json.dumps({"deleted": deleted}))
                return 1
            if not result:
                print("set_property returned:", json.dumps(result)[:300])
                print(json.dumps({"deleted": deleted}))
                return 1
        res = proto.get_properties([{"did": did, "siid": 8, "piid": 2}])
        read = res[0].get("value") if res and isinstance(res[0], dict) else None
        if read is None:  # no value back is a mismatch, reported in plain words, not a traceback
            print("read-back has no value for the schedule entry: counted as a mismatch")
            print(json.dumps({"deleted": deleted}))
            return 1
        print(json.dumps({"read": read, "deleted": deleted}))
        return 0
    raise SystemExit("mode must be probe, read, check, write, delete or sync")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
