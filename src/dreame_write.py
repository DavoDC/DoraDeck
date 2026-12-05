#!/usr/bin/env python3
"""dreame_write: the ONLY module that can change a robot schedule. DISABLED by default on purpose.

Gates, every one must pass before anything is sent:
  1. config/WRITE_APPROVED exists and lists the exact task string (one per line). The owner creates it.
  2. Exactly one task per call, its id must not already be on the robot.
  3. The current schedule is saved to config/snapshots/ first (the undo record).
  4. The transport must be enabled (ContainerTransport.ENABLED, flipped only after the probe step).
After the send the schedule is read back and compared; a mismatch is reported, never hidden.
doradeck_web never imports this module (a test enforces that).
"""
import subprocess
import sys
import time
from pathlib import Path

import dreame_sched as ds

APPROVAL_FILE = ds.REPO_ROOT / "config" / "WRITE_APPROVED"
SNAPSHOT_DIR = ds.REPO_ROOT / "config" / "snapshots"


class WriteRefused(Exception):
    """A gate said no. Nothing was sent."""


def _check_task(task):
    if ";" in task or task.count("-") < 8 or ":" not in task:
        raise WriteRefused("exactly one well-formed task string is needed (one task per call)")
    if not ds.parse_schedule(task):
        raise WriteRefused("task string does not parse as one task")
    return ds.parse_schedule(task)[0]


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
    snap.mkdir(parents=True, exist_ok=True)
    (snap / f"snapshot-{time.strftime('%Y%m%d-%H%M%S')}.txt").write_text(existing_raw + "\n", encoding="utf-8")
    transport.send(merged)
    after = transport.read()
    return {"sent": merged, "verified": after == merged, "read_back": after}


class ContainerTransport:
    """Runs scripts/ha_container_write.py inside the HA container (it holds the Dreame login).

    ENABLED stays False until the probe mode has shown the integration's protocol class works
    and the owner has agreed; flipping it is a reviewed code change, not a runtime switch.
    """
    ENABLED = False
    CONTAINER = "homeassistant"
    SCRIPT = ds.REPO_ROOT / "scripts" / "ha_container_write.py"

    def _run(self, mode, value=None):
        if not self.ENABLED:
            raise WriteRefused("transport is disabled: probe it and get the owner's OK first")
        subprocess.run(["docker", "cp", str(self.SCRIPT), f"{self.CONTAINER}:/tmp/ha_container_write.py"],
                       check=True, timeout=30)
        cmd = ["docker", "exec", self.CONTAINER, "python", "-I", "/tmp/ha_container_write.py", mode]
        return subprocess.run(cmd, input=value, text=True, capture_output=True, timeout=60, check=True).stdout

    def send(self, value):
        self._run("write", value)

    def read(self):
        settings = ds.load_settings()
        attrs = ds.ha_get("/api/states/" + settings["entity"], settings).get("attributes", {})
        tasks = ds.tasks_from_attribute(attrs.get("schedule"))
        return ";".join(_raw(t) for t in tasks)


def _raw(t):
    mask = t["repeats"]
    opts = ",".join(t["options"]) if t["options"] else "0"
    return f'{t["id"]}-{1 if t["enabled"] else 2}-{t["time"]}-{mask}-{0 if t["once"] else 1}-{t["map_id"]}-{t["suction"]}-{t["water"]}-{opts}'


def main(argv):
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
