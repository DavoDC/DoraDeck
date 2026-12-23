"""Lifecycle verbs for the DoraDeck editor: --launch, --stop, --check, --preflight (WS-001..005, 010, 151).

Launch is invisible: run it under pythonw, it checks the setup, replaces an earlier DoraDeck on the
port, starts a detached windowless pythonw child, opens http://localhost:PORT/ and returns.
A failed preflight shows one message box and a log line. A foreign process on the port is never killed:
only an instance that identifies itself as DoraDeck through /api/build is replaced or stopped.
Every spawn passes CREATE_NO_WINDOW. Nothing here sends anything to the robot.
"""
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "config.json"
LOG_PATH = ROOT / "data" / "logs" / "launch.log"
SCRIPT = Path(__file__).resolve().parent / "doradeck_edit.py"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
READY_SECONDS = 15


def url_for(port):
    """The one place a user-facing URL is made (WS-007): localhost, never the IP literal."""
    return f"http://localhost:{port}/"


def parse_netstat_all(text, port):
    """PIDs LISTENING on exactly this local port, in netstat order, from `netstat -ano -p tcp` text."""
    pattern = re.compile(rf"^\s*TCP\s+(\S*):{int(port)}\s+\S+\s+LISTENING\s+(\d+)\s*$", re.M)
    # only listeners that overlap the 127.0.0.1 bind count; tailscaled serving the tailnet IP (100.x, fd7a:) on the same port does not
    clash = lambda a: a.startswith("127.") or a in ("0.0.0.0", "[::]", "[::1]", "")  # noqa: E731
    return list(dict.fromkeys(int(m.group(2)) for m in pattern.finditer(text) if clash(m.group(1))))


def parse_netstat(text, port):
    """First PID LISTENING on exactly this local port, or None."""
    pids = parse_netstat_all(text, port)
    return pids[0] if pids else None


def _cmdline(pid):
    """Command line of a process, or None when it cannot be read (gone, or no access)."""
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                              f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
                             capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return out or None


def _is_doradeck(cmdline, script=SCRIPT):
    """True only for a Python process whose script is this checkout's doradeck_edit.py, given as a full path.

    A copy in another checkout, an editor holding the file and a relative path do not count.
    """
    if not cmdline:
        return False
    try:
        parts = [p.strip('"') for p in shlex.split(cmdline, posix=False)]
    except ValueError:  # unbalanced quote: not a command line we can read
        return False
    if len(parts) < 2 or not re.fullmatch(r"python[w]?(3(\.\d+)?)?(\.exe)?", os.path.basename(parts[0]).lower()):
        return False
    first = next((p for p in parts[1:] if not p.startswith("-")), "")  # the script is the first non-flag argument
    return os.path.isabs(first) and os.path.normcase(os.path.abspath(first)) == os.path.normcase(os.path.abspath(str(script)))


def port_owner(port, cmdline_of=_cmdline):
    """The listener on the port that runs doradeck_edit.py; else the first listener (a foreign holder), else None."""
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True, text=True, timeout=15,
                             creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):   # netstat missing or hung: no listener can be seen
        return []
    pids = parse_netstat_all(out, port)
    for pid in pids:
        if _is_doradeck(cmdline_of(pid)):
            return pid
    return pids[0] if pids else None


def build_info(port, timeout=2.0):
    """/api/build of whatever answers on the port, or None. Loopback only, proxies ignored."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/build", timeout=timeout) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        return info if isinstance(info, dict) else None
    except (OSError, ValueError):
        return None


def check_line(port, pid_of=port_owner, info_of=build_info):
    info = info_of(port)
    if not info:
        return f"not running on port {port}"
    return (f"running {url_for(port)} pid {pid_of(port)} boot {info.get('boot_id')} "
            f"sha {info.get('sha')}{' dirty' if info.get('dirty') else ''}")


def preflight(port, config_path=CONFIG_PATH, owner_of=port_owner, info_of=build_info):
    """Human-readable problems that stop a launch; empty means go."""
    problems = []
    if not Path(config_path).exists():
        problems.append(f"config file missing: {config_path} (copy config/config.example.json and fill it in)")
    pid = owner_of(port)
    if pid and (info_of(port) or {}).get("repo") != "DoraDeck":
        problems.append(f"port {port} is held by pid {pid}, which is not DoraDeck; pass --port N or stop it")
    return problems


def _log(message, path=LOG_PATH):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}\n")
    if sys.stdout is not None:
        print(message)


def _message_box(text):
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "DoraDeck", 0x10)
    except Exception:  # noqa: BLE001 - no GUI available: the log line still exists
        pass


def _kill(pid, cmdline_of=_cmdline):
    """taskkill a PID, but only if its command line runs doradeck_edit.py right now (the port may have changed hands)."""
    if not _is_doradeck(cmdline_of(pid)):
        return False
    subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=15, creationflags=NO_WINDOW)
    return True


def _spawn(cmd, flags):
    """Detached child; its output goes to data/logs/editor.log (WS-004), never to the caller's pipes."""
    log_file = LOG_PATH.with_name("editor.log")
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with open(log_file, "a", encoding="utf-8") as out:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                         close_fds=True, creationflags=flags, cwd=str(ROOT))


def _pythonw():
    candidate = Path(sys.executable).with_name("pythonw.exe")
    return str(candidate) if candidate.exists() else sys.executable


def launch(port, open_browser=True, config_path=CONFIG_PATH, owner_of=port_owner, info_of=build_info,
           kill=_kill, spawn=_spawn, open_url=webbrowser.open, sleep=time.sleep, log=_log,
           message_box=_message_box):
    problems = preflight(port, config_path, owner_of, info_of)
    if problems:
        log("preflight failed: " + "; ".join(problems))
        message_box("DoraDeck cannot start:\n\n" + "\n".join(problems))
        return 1
    old = owner_of(port)
    if old:
        if not kill(old):  # not this checkout's server: refuse before spawning a second one
            log(f"start refused: port {port} is held by pid {old}, which is not this checkout's DoraDeck")
            message_box(f"DoraDeck could not replace the instance on port {port}: it is not from this checkout.\nStop it first.")
            return 1
        log(f"replacing earlier DoraDeck on port {port} (pid {old}); the open page reloads itself")
        for _ in range(30):
            if not owner_of(port):
                break
            sleep(0.1)
    cmd = [_pythonw(), str(SCRIPT), "--no-browser", "--watch", "--port", str(port)]
    spawn(cmd, NO_WINDOW | DETACHED)
    for _ in range(READY_SECONDS * 10):
        if (info_of(port) or {}).get("repo") == "DoraDeck":
            break
        sleep(0.1)
    else:
        log(f"started but not answering on port {port} after {READY_SECONDS}s; see data/logs/editor.log")
        message_box(f"DoraDeck started but is not answering on port {port}.\nSee data/logs/editor.log")
        return 1
    if old and owner_of(port) == old:  # the old instance never let go: the page we would open is still the old one
        log(f"start refused: earlier DoraDeck (pid {old}) still holds port {port}")
        message_box(f"DoraDeck could not replace the earlier instance on port {port}.\nSee data/logs/editor.log")
        return 1
    log(f"launched {url_for(port)}")
    if open_browser and not old:  # replacing a running instance: its open tab reloads itself, a new tab on every reload piles up
        open_url(url_for(port))
    return 0


def stop(port, owner_of=port_owner, info_of=build_info, kill=_kill, log=_log):
    pid = owner_of(port)
    if not pid:
        log(f"nothing running on port {port}")
        return 0
    if (info_of(port) or {}).get("repo") != "DoraDeck":
        log(f"port {port} is held by pid {pid}, which is not DoraDeck; not touching it")
        return 1
    if not kill(pid):
        log(f"port {port} is held by pid {pid}, which is not this checkout's DoraDeck; not touching it")
        return 1
    log(f"stopped DoraDeck on port {port} (pid {pid})")
    return 0


def autostart(on, port, startup_dir=None, log=_log):
    """Add or remove the logon script that runs --launch hidden, with no browser tab."""
    folder = Path(startup_dir or Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup")
    script = folder / "DoraDeck.vbs"
    if not on:
        script.unlink(missing_ok=True)
        log("autostart off")
        return 0
    cmd = f'""{_pythonw()}"" ""{SCRIPT}"" --launch --no-browser --port {int(port)}'
    script.write_text(f'CreateObject("WScript.Shell").Run "{cmd}", 0, False\n', encoding="utf-8")
    log(f"autostart on: {script}")
    return 0
