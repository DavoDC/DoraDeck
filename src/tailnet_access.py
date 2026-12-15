"""Set up, check and remove the `tailscale serve` mapping that publishes the DoraDeck editor to the tailnet.

`python src/tailnet_access.py status|apply|remove` (no action: `status`). Port 8478, the same port on both sides.

What it does: `apply` runs `tailscale serve --bg --http=8478 http://127.0.0.1:8478` (plain HTTP, WireGuard already
encrypts the tailnet hop), `status` only reads, `remove` runs `tailscale serve --http=8478 off`. Idempotent: `apply`
on an existing mapping and `remove` on a missing one change nothing. Anything unreadable fails closed (reports
unknown and touches nothing).

Preflight (apply only): if config/tailnet.json has an "expected_tailnet" key, `tailscale status --json` must name
that tailnet (CurrentTailnet.MagicDNSSuffix or .Name, case-insensitive) or apply refuses. No key means no check.
A config file that cannot be parsed, or a status that cannot be read while the key is set, also refuses.

Hard limits, pinned by tests/test_tailnet_access.py: only the `serve` and `status` subcommands of the Tailscale CLI
are ever run, and no argument may contain `funnel` or `reset`. This module never raises its own privileges: when
Tailscale answers that the command needs an administrator it prints that in plain English and exits non-zero.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

PORT = 8478
BACKEND = f"http://127.0.0.1:{PORT}"
PROGRAM_FILES_TAILSCALE = r"C:\Program Files\Tailscale\tailscale.exe"
ALLOWED_SUBCOMMANDS = ("serve", "status")
FORBIDDEN_WORDS = ("funnel", "reset")
CMD_TIMEOUT_SECONDS = 30
CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "tailnet.json"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

MAPPED, ABSENT, CONFLICT, UNKNOWN = "mapped", "absent", "conflict", "unknown"
EXIT_OK, EXIT_FAILED, EXIT_DENIED, EXIT_NOT_FOUND = 0, 1, 2, 3

log = logging.getLogger("tailnet_access")
_DENIED_MARKERS = ("access denied", "access is denied", "permission denied", "administrator", "must be run as")
_LISTENER = re.compile(r"^(https?)://([^\s:/]+)(?::(\d+))?\s*\((.*)\)\s*$", re.IGNORECASE)
_PROXY = re.compile(r"^\|--\s+(\S+)\s+proxy\s+(\S+)\s*$", re.IGNORECASE)


class TailscaleError(Exception):
    """A tailscale call failed; `code` is the process exit code to return and `message` is for the user."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def find_tailscale() -> str | None:
    """tailscale.exe from PATH, else the standard install folder, else None."""
    found = shutil.which("tailscale")
    if found:
        return found
    return PROGRAM_FILES_TAILSCALE if os.path.isfile(PROGRAM_FILES_TAILSCALE) else None


def run_ts(exe: str, args: list[str]) -> subprocess.CompletedProcess:
    """Run one tailscale command (allowlisted subcommands only, never funnel or reset), timed and logged."""
    if not args or args[0] not in ALLOWED_SUBCOMMANDS:
        raise ValueError(f"tailscale subcommand not allowed: {args[:1]}")
    if any(word in arg.lower() for arg in args for word in FORBIDDEN_WORDS):
        raise ValueError(f"tailscale argument not allowed: {args}")
    started = time.monotonic()
    try:
        result = subprocess.run([exe, *args], capture_output=True, text=True,
                                timeout=CMD_TIMEOUT_SECONDS, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise TailscaleError(EXIT_FAILED, f"tailscale {' '.join(args)} did not answer within {CMD_TIMEOUT_SECONDS} seconds.")
    except OSError as exc:
        raise TailscaleError(EXIT_NOT_FOUND, f"Could not run tailscale: {exc}")
    elapsed_ms = int((time.monotonic() - started) * 1000)
    log.info("EVENT=tailnet_cmd args=%s exit_code=%s elapsed_ms=%s", " ".join(args), result.returncode, elapsed_ms)
    return result


def _checked(exe: str, args: list[str]) -> subprocess.CompletedProcess:
    result = run_ts(exe, args)
    if result.returncode != 0:
        text = f"{result.stdout or ''}\n{result.stderr or ''}"
        if any(marker in text.lower() for marker in _DENIED_MARKERS):
            raise TailscaleError(
                EXIT_DENIED,
                "Tailscale refused: this needs an administrator. Nothing was changed and this tool will not "
                "raise its own privileges. Open an administrator terminal and run "
                "python src\\tailnet_access.py apply again.")
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        raise TailscaleError(EXIT_FAILED, f"tailscale {' '.join(args)} failed (exit {result.returncode}): "
                                          f"{detail[0] if detail else 'no output'}")
    return result


def _status_json(exe: str) -> dict | None:
    """`tailscale status --json` as a dict, or None when it cannot be read."""
    try:
        data = json.loads(_checked(exe, ["status", "--json"]).stdout)
    except (TailscaleError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _norm(value) -> str:
    return str(value or "").strip().rstrip(".").lower()


def owner_url(exe: str) -> str:
    """The URL the owner types on any tailnet device, from Self.DNSName in the status (never hardcoded)."""
    data = _status_json(exe) or {}
    self_entry = data.get("Self") if isinstance(data.get("Self"), dict) else {}
    name = _norm(self_entry.get("DNSName"))
    return f"http://{name}:{PORT}/" if name else f"http://<tailnet name unknown>:{PORT}/"


def preflight_tailnet(exe: str) -> str | None:
    """A refusal message when the active tailnet is not the expected one, else None (apply may go ahead)."""
    if not CONFIG_PATH.exists():
        return None
    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return f"config/tailnet.json could not be read ({exc.__class__.__name__}). Nothing was changed."
    if not isinstance(config, dict):
        return "config/tailnet.json is not a JSON object. Nothing was changed."
    if "expected_tailnet" not in config:
        return None
    expected = _norm(config["expected_tailnet"])
    status = _status_json(exe)
    if status is None:
        return "Could not read `tailscale status --json`, so the expected tailnet cannot be checked. Nothing was changed."
    current = status.get("CurrentTailnet") if isinstance(status.get("CurrentTailnet"), dict) else {}
    seen = {_norm(current.get(key)) for key in ("MagicDNSSuffix", "Name")} - {""}
    if expected and expected in seen:
        return None
    return ("Tailscale is not on the expected tailnet (expected_tailnet in config/tailnet.json does not match "
            "the active tailnet). Nothing was changed.")


def parse_serve_status(text: str, port: int = PORT) -> str:
    """MAPPED, ABSENT, CONFLICT or UNKNOWN for our port, from `tailscale serve status` text.

    MAPPED: our port is served over HTTP and proxies to our backend only. CONFLICT: our port is served differently
    (HTTPS, another target, Funnel on, or extra proxies): not ours to change. UNKNOWN: text we cannot read."""
    stripped = (text or "").strip()
    if not stripped or stripped.lower().startswith("no serve config"):
        return ABSENT
    listeners = []  # [scheme, port, tags, proxy targets]
    # tailscale prints one URL line per name (short and full) and ONE proxy block under the group, so URL lines
    # that follow each other share a single proxy list.
    group_proxies, group_open = [], False
    for line in stripped.splitlines():
        m = _LISTENER.match(line.strip())
        if m:
            if not group_open:
                group_proxies, group_open = [], True
            scheme, _host, p, tags = m.groups()
            listeners.append([scheme.lower(), int(p) if p else (443 if scheme.lower() == "https" else 80), tags, group_proxies])
            continue
        m = _PROXY.match(line.strip())
        if m and listeners:
            group_open = False
            group_proxies.append((m.group(1), m.group(2).rstrip("/")))
    if not listeners:
        return UNKNOWN
    ours = [entry for entry in listeners if entry[1] == port]
    if not ours:
        return ABSENT
    for scheme, _p, tags, proxies in ours:
        if scheme != "http" or "funnel on" in tags.lower() or ("/", BACKEND) not in proxies or len(proxies) != 1:
            return CONFLICT
    return MAPPED


def _read_state(exe: str) -> str:
    return parse_serve_status(_checked(exe, ["serve", "status"]).stdout, PORT)


def _report_state(state: str, exe: str) -> None:
    if state == MAPPED:
        print(f"Tailnet access: SET UP (HTTP, port {PORT} -> {BACKEND}).")
        print(f"Tailnet URL: {owner_url(exe)}")
    elif state == ABSENT:
        print(f"Tailnet access: NOT set up. Run apply to publish port {PORT} to the tailnet.")
    elif state == CONFLICT:
        print(f"Tailnet access: port {PORT} is already served in a different way (HTTPS, other target, Funnel or "
              "public). Nothing was changed; check `tailscale serve status` by hand.")
    else:
        print("Tailnet access: UNKNOWN. Could not read `tailscale serve status`. Nothing was changed.")


def status(exe: str) -> int:
    state = _read_state(exe)
    _report_state(state, exe)
    log.info("EVENT=tailnet_status state=%s port=%s", state, PORT)
    return EXIT_FAILED if state == UNKNOWN else EXIT_OK


def apply(exe: str) -> int:
    state = _read_state(exe)
    if state == MAPPED:
        print("Tailnet access is already set up. Nothing changed.")
        _report_state(state, exe)
        log.info("EVENT=tailnet_apply result=already_set port=%s", PORT)
        return EXIT_OK
    if state != ABSENT:
        _report_state(state, exe)
        log.info("EVENT=tailnet_apply result=refused state=%s", state)
        return EXIT_FAILED
    refusal = preflight_tailnet(exe)
    if refusal:
        print(refusal)
        log.info("EVENT=tailnet_apply result=refused preflight port=%s", PORT)
        return EXIT_FAILED
    _checked(exe, ["serve", "--bg", f"--http={PORT}", BACKEND])
    verified = _read_state(exe)
    log.info("EVENT=tailnet_apply result=%s port=%s", "applied" if verified == MAPPED else "not_verified", PORT)
    if verified != MAPPED:
        print("The serve command ran but `tailscale serve status` does not show the mapping. Check it by hand.")
        return EXIT_FAILED
    print("Applied and verified.")
    _report_state(verified, exe)
    return EXIT_OK


def remove(exe: str) -> int:
    state = _read_state(exe)
    if state == ABSENT:
        print("Tailnet access is already removed. Nothing changed.")
        log.info("EVENT=tailnet_remove result=already_absent port=%s", PORT)
        return EXIT_OK
    if state != MAPPED:
        _report_state(state, exe)
        log.info("EVENT=tailnet_remove result=refused state=%s", state)
        return EXIT_FAILED
    _checked(exe, ["serve", f"--http={PORT}", "off"])
    verified = _read_state(exe)
    log.info("EVENT=tailnet_remove result=%s port=%s", "removed" if verified == ABSENT else "not_verified", PORT)
    if verified != ABSENT:
        print("The remove command ran but the mapping still shows in `tailscale serve status`. Check it by hand.")
        return EXIT_FAILED
    print("Removed and verified. The tailnet can no longer reach the editor.")
    return EXIT_OK


def init(exe: str) -> int:
    """Create config/tailnet.json (gitignored) allowing only this profile's own login. Never overwrites, never prints the login."""
    if CONFIG_PATH.exists():
        print(f"{CONFIG_PATH.name} already exists; left as it is.")
        return EXIT_OK
    data = _status_json(exe) or {}
    self_entry = data.get("Self") if isinstance(data.get("Self"), dict) else {}
    users = data.get("User") if isinstance(data.get("User"), dict) else {}
    entry = users.get(str(self_entry.get("UserID"))) if self_entry.get("UserID") is not None else None
    login = entry.get("LoginName") if isinstance(entry, dict) else None
    if not isinstance(login, str) or "@" not in login:
        print("Could not read this device's own login from tailscale status (a tagged device has none). "
              f"Create {CONFIG_PATH.name} by hand from tailnet.example.json.")
        return EXIT_FAILED
    CONFIG_PATH.write_text(json.dumps({"allowed_logins": [login]}, indent=2) + "\n", encoding="utf-8")
    log.info("EVENT=tailnet_init logins=1")
    print(f"Wrote {CONFIG_PATH.name} with 1 allowed login (the owner of this device).")
    return EXIT_OK


ACTIONS = {"status": status, "apply": apply, "remove": remove, "init": init}


def run_action(action: str) -> int:
    """Run one action end to end: locate tailscale, do it, turn failures into a message and an exit code."""
    started = time.monotonic()
    # The human-readable result is held back and printed after the log lines, so the answer is one block.
    message = io.StringIO()
    try:
        exe = find_tailscale()
        if exe is None:
            raise TailscaleError(EXIT_NOT_FOUND, "Tailscale was not found (not on PATH and not in "
                                                 f"{PROGRAM_FILES_TAILSCALE}). Install Tailscale first.")
        with contextlib.redirect_stdout(message):
            code = ACTIONS[action](exe)
    except TailscaleError as err:
        message.write(err.message + "\n")
        log.warning("EVENT=tailnet_error action=%s exit_code=%s", action, err.code)
        code = err.code
    elapsed_ms = int((time.monotonic() - started) * 1000)
    log.info("EVENT=tailnet_done action=%s exit_code=%s elapsed_ms=%s", action, code, elapsed_ms)
    print(message.getvalue().rstrip("\n"))
    print(f"[{action}] exit {code}, {elapsed_ms} ms")
    return code


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=f"Set up, check or remove tailnet access to the DoraDeck editor (port {PORT})")
    parser.add_argument("action", nargs="?", default="status", choices=sorted(ACTIONS))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
    return run_action(args.action)


if __name__ == "__main__":
    raise SystemExit(main())
