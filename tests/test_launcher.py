"""Launcher: lifecycle verbs without ever starting a real process."""
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import doradeck_edit as de
import launcher

SRC = Path(__file__).parent.parent / "src"
FIXTURE = Path(__file__).parent / "fixtures" / "ha_state_sample.json"
NETSTAT = """\
  Proto  Local Address          Foreign Address        State           PID
  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       1004
  TCP    127.0.0.1:8478         0.0.0.0:0              LISTENING       4242
  TCP    127.0.0.1:8478         127.0.0.1:50000        ESTABLISHED     4242
  TCP    [::1]:18478            [::]:0                 LISTENING       999
"""


@pytest.fixture
def live():
    settings = {"url": "http://127.0.0.1:1", "token": "t", "entity": "vacuum.dora_l40"}
    srv = de.make_server("127.0.0.1", 0, settings, str(FIXTURE))
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def test_parse_netstat_finds_only_the_exact_listening_port():
    assert launcher.parse_netstat(NETSTAT, 8478) == 4242
    assert launcher.parse_netstat(NETSTAT, 847) is None
    assert launcher.parse_netstat(NETSTAT, 18478) == 999
    assert launcher.parse_netstat(NETSTAT, 9999) is None


def test_build_info_reads_a_running_editor_and_none_for_a_dead_port(live):
    info = launcher.build_info(live)
    assert info["repo"] == "DoraDeck" and info["boot_id"]
    assert launcher.build_info(1) is None


def test_check_line_has_url_pid_boot_and_sha(live):
    line = launcher.check_line(live, pid_of=lambda port: 777)
    assert f"http://localhost:{live}/" in line and "pid 777" in line and "boot " in line
    assert launcher.check_line(1, pid_of=lambda port: None).startswith("not running")


def test_preflight_flags_missing_config_and_a_foreign_port_owner(tmp_path):
    problems = launcher.preflight(8478, config_path=tmp_path / "nope.json", owner_of=lambda p: 55,
                                  info_of=lambda p: None)
    text = " ".join(problems)
    assert "config" in text and "pid 55" in text
    ok = tmp_path / "config.json"
    ok.write_text("{}")
    assert launcher.preflight(8478, config_path=ok, owner_of=lambda p: None, info_of=lambda p: None) == []
    # our own previous instance on the port is not a problem, it is replaced
    assert launcher.preflight(8478, config_path=ok, owner_of=lambda p: 55,
                              info_of=lambda p: {"repo": "DoraDeck"}) == []


def test_launch_replaces_own_instance_spawns_windowless_and_opens_localhost(tmp_path):
    calls = {"killed": [], "spawned": [], "opened": []}
    ok = tmp_path / "config.json"
    ok.write_text("{}")
    rc = launcher.launch(8478, config_path=ok, owner_of=lambda p: 55 if not calls["spawned"] else 56,
                         info_of=lambda p: {"repo": "DoraDeck", "sha": "abc"},
                         kill=lambda p: calls["killed"].append(p) or True,
                         spawn=lambda cmd, flags: calls["spawned"].append((cmd, flags)),
                         open_url=calls["opened"].append, sleep=lambda s: None, log=lambda m: None)
    assert rc == 0 and calls["killed"] == [55]
    cmd, flags = calls["spawned"][0]
    assert Path(cmd[0]).name.lower() in ("pythonw.exe", Path(sys.executable).name.lower())
    assert "--no-browser" in cmd and "--port" in cmd and "8478" in cmd
    assert "--watch" in cmd  # BL-2: a launched server restarts itself when the source changes
    assert flags & subprocess.CREATE_NO_WINDOW
    assert calls["opened"] == []  # a reload: the tab already open reloads itself on the new boot, never a second tab


def test_launch_opens_the_browser_only_on_a_fresh_start(tmp_path):
    opened, up = [], []
    ok = tmp_path / "config.json"
    ok.write_text("{}")
    rc = launcher.launch(8478, config_path=ok, owner_of=lambda p: 56 if up else None,
                         info_of=lambda p: {"repo": "DoraDeck"} if up else None, kill=lambda p: None,
                         spawn=lambda cmd, flags: up.append(1), open_url=opened.append, sleep=lambda s: None,
                         log=lambda m: None)
    assert rc == 0 and opened == ["http://localhost:8478/"]


def test_launch_with_failed_preflight_spawns_nothing(tmp_path):
    shown, spawned = [], []
    rc = launcher.launch(8478, config_path=tmp_path / "nope.json", owner_of=lambda p: None,
                         info_of=lambda p: None, kill=lambda p: None, spawn=lambda c, f: spawned.append(c),
                         open_url=lambda u: None, sleep=lambda s: None, log=lambda m: None,
                         message_box=shown.append)
    assert rc == 1 and spawned == [] and shown and "config" in shown[0]


def test_stop_kills_only_a_doradeck_owner():
    killed = []
    assert launcher.stop(8478, owner_of=lambda p: 9, info_of=lambda p: {"repo": "DoraDeck"},
                         kill=lambda p: killed.append(p) or True, log=lambda m: None) == 0 and killed == [9]
    killed.clear()
    assert launcher.stop(8478, owner_of=lambda p: 9, info_of=lambda p: None,
                         kill=lambda p: killed.append(p) or True, log=lambda m: None) == 1 and killed == []
    assert launcher.stop(8478, owner_of=lambda p: None, info_of=lambda p: None,
                         kill=lambda p: killed.append(p) or True, log=lambda m: None) == 0


def console_spawns_without_flag(text):
    """Source snippets of subprocess calls that pass no creationflags."""
    bad = []
    for m in re.finditer(r"subprocess\.(run|Popen|check_output|check_call|call)\(", text):
        call = text[m.start():m.start() + 600]
        depth, end = 0, len(call)
        for i, ch in enumerate(call):
            depth += ch == "("
            depth -= ch == ")"
            if depth == 0 and ch == ")":
                end = i
                break
        if "creationflags" not in call[:end + 1]:
            bad.append(call[:60])
    return bad


def test_the_scan_catches_a_bare_spawn_and_accepts_a_flagged_one():
    assert console_spawns_without_flag('x = subprocess.run(["git", "log"], timeout=5)')
    assert console_spawns_without_flag('subprocess.Popen(cmd,\n  stdout=PIPE)\ny = 1')
    assert not console_spawns_without_flag('subprocess.run(["git"], timeout=5,\n  creationflags=NO_WINDOW)')


def test_every_subprocess_call_in_src_is_windowless():
    """WS-151: a pythonw parent has no console, so each console child would flash a window."""
    offenders = [f"{p.name}: {b!r}" for p in SRC.glob("*.py")
                 for b in console_spawns_without_flag(p.read_text(encoding="utf-8"))]
    assert offenders == []


def test_launch_reports_a_server_that_never_answers_and_opens_no_browser(tmp_path):
    ok = tmp_path / "config.json"
    ok.write_text("{}")
    logged, shown, opened = [], [], []
    rc = launcher.launch(8478, config_path=ok, owner_of=lambda p: None, info_of=lambda p: None,
                         kill=lambda p: None, spawn=lambda c, f: None, open_url=opened.append,
                         sleep=lambda s: None, log=logged.append, message_box=shown.append)
    assert rc == 1 and opened == []
    assert logged and "not answering" in logged[0] and shown and "editor.log" in shown[0]


def test_port_owner_reads_netstat_output(monkeypatch):
    out = "  TCP    127.0.0.1:8478    0.0.0.0:0    LISTENING    4321\n"
    monkeypatch.setattr(launcher.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=out, stderr=""))
    assert launcher.port_owner(8478) == 4321
    assert launcher.port_owner(9999) is None


def test_log_appends_a_timestamped_line_and_creates_the_folder(tmp_path, capsys):
    target = tmp_path / "deep" / "launcher.log"
    launcher._log("hello", target)
    launcher._log("again", target)
    lines = target.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and lines[0].endswith(" hello") and lines[1].endswith(" again")
    assert "hello" in capsys.readouterr().out


OTHER_CHECKOUT = r"C:\elsewhere\DoraDeck\src\doradeck_edit.py"


def test_is_doradeck_accepts_only_python_running_this_checkouts_script():
    script = str(launcher.SCRIPT)
    assert launcher._is_doradeck(f'"C:\\Py\\pythonw.exe" "{script}" --port 8478')
    assert launcher._is_doradeck(f"pythonw.exe {script.upper()} --no-browser --port 8478")  # Windows paths are case-insensitive
    assert launcher._is_doradeck(f"python {script}")
    assert not launcher._is_doradeck(f"pythonw.exe {OTHER_CHECKOUT} --port 8478")  # same file name, another checkout
    assert not launcher._is_doradeck(f"notepad.exe {script}")  # an editor holding the file
    assert not launcher._is_doradeck(f"python other.py {script}")  # the file is an argument, not the script
    assert not launcher._is_doradeck("python doradeck_edit.py --port 8478")  # relative: cannot be proven ours
    assert not launcher._is_doradeck('python "unclosed')
    assert not launcher._is_doradeck(None) and not launcher._is_doradeck("")


def test_the_start_command_uses_the_full_script_path(tmp_path):
    calls = {"spawned": []}
    ok = tmp_path / "config.json"
    ok.write_text("{}")
    launcher.launch(8478, config_path=ok, owner_of=lambda p: None, info_of=lambda p: {"repo": "DoraDeck"},
                    kill=lambda p: True, spawn=lambda cmd, flags: calls["spawned"].append(cmd),
                    open_url=lambda u: None, sleep=lambda s: None, log=lambda m: None)
    assert Path(calls["spawned"][0][1]).is_absolute()
    assert calls["spawned"][0][1] == str(launcher.SCRIPT)


STARTERS = ("scripts/run.bat", "scripts/DoraDeck.bat")


def test_tracked_starters_start_the_server_by_full_path():
    """A relative server command line is refused by stop and hot reload, so every starter must pass the full path."""
    root = Path(__file__).parent.parent
    for name in STARTERS:
        text = (root / name).read_text(encoding="utf-8", errors="replace")
        calls = [line for line in text.splitlines()
                 if "doradeck_edit.py" in line and not line.lstrip().lower().startswith("rem")]
        assert calls, f"{name}: no line starts the server"
        for line in calls:
            expanded = line.replace("%~dp0", str(root / "scripts") + "\\")  # what cmd.exe passes to Windows
            quoted = re.search(r'"([^"]*doradeck_edit\.py)"', expanded)
            assert quoted, f"{name}: server path is not quoted via %~dp0: {line.strip()}"
            assert launcher._is_doradeck(f'python "{quoted.group(1)}" --port 8478'), f"{name}: {line.strip()}"


def test_kill_uses_taskkill_without_a_console_window(monkeypatch):
    seen = {}
    monkeypatch.setattr(launcher.subprocess, "run", lambda cmd, **k: seen.update(cmd=cmd, **k))
    launcher._kill(77, cmdline_of=lambda pid: f"pythonw.exe {launcher.SCRIPT} --port 8478")
    assert seen["cmd"][:3] == ["taskkill", "/PID", "77"] and seen["creationflags"] == launcher.NO_WINDOW


def test_kill_leaves_another_checkouts_server_alone(monkeypatch):
    seen = []
    monkeypatch.setattr(launcher.subprocess, "run", lambda cmd, **k: seen.append(cmd))
    assert launcher._kill(77, cmdline_of=lambda pid: f"pythonw.exe {OTHER_CHECKOUT} --port 8478") is False
    assert seen == []


def test_stop_and_launch_refuse_when_the_owner_cannot_be_killed(tmp_path):
    logged, shown, spawned = [], [], []
    assert launcher.stop(8478, owner_of=lambda p: 9, info_of=lambda p: {"repo": "DoraDeck"},
                         kill=lambda p: False, log=logged.append) == 1
    assert logged and "stopped" not in logged[0]
    ok = tmp_path / "config.json"
    ok.write_text("{}")
    rc = launcher.launch(8478, config_path=ok, owner_of=lambda p: 55, info_of=lambda p: {"repo": "DoraDeck"},
                         kill=lambda p: False, spawn=lambda c, f: spawned.append(c), open_url=lambda u: None,
                         sleep=lambda s: None, log=lambda m: None, message_box=shown.append)
    assert rc == 1 and spawned == [] and shown


def test_kill_refuses_a_pid_that_is_not_running_doradeck(monkeypatch):
    seen = []
    monkeypatch.setattr(launcher.subprocess, "run", lambda cmd, **k: seen.append(cmd))
    for cmdline in (r"node.exe server.js 8478", "", None):
        assert launcher._kill(77, cmdline_of=lambda pid, c=cmdline: c) is False
    assert seen == []


TWO_LISTENERS = """\
  TCP    127.0.0.1:8478         0.0.0.0:0              LISTENING       111
  TCP    0.0.0.0:8478           0.0.0.0:0              LISTENING       222
"""


def test_port_owner_prefers_the_listener_running_doradeck(monkeypatch):
    assert launcher.parse_netstat_all(TWO_LISTENERS, 8478) == [111, 222]
    monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": TWO_LISTENERS})())
    cmd = {111: "node.exe other.js", 222: f"pythonw.exe {launcher.SCRIPT} --port 8478"}
    assert launcher.port_owner(8478, cmdline_of=cmd.get) == 222
    cmd = {111: f"pythonw.exe {OTHER_CHECKOUT} --port 8478", 222: f"pythonw.exe {launcher.SCRIPT} --port 8478"}
    assert launcher.port_owner(8478, cmdline_of=cmd.get) == 222  # another checkout's server on the port is not ours
    cmd = {111: "node.exe other.js", 222: "python other.py"}
    assert launcher.port_owner(8478, cmdline_of=cmd.get) == 111  # none is ours: the first, so preflight still reports a foreign holder


def test_tailnet_listener_on_the_same_port_is_not_a_clash():
    out = ("  TCP    100.64.0.1:8478     0.0.0.0:0              LISTENING       20448\n"
           "  TCP    [fd7a:115c:a1e0::1]:8478  [::]:0       LISTENING       20448\n")
    assert launcher.parse_netstat_all(out, 8478) == []
    assert launcher.parse_netstat_all(out + "  TCP    127.0.0.1:8478         0.0.0.0:0              LISTENING       5\n", 8478) == [5]


def test_autostart_writes_and_removes_a_hidden_logon_script(tmp_path):
    import launcher as lc
    assert lc.autostart(True, 8478, startup_dir=tmp_path, log=lambda _m: None) == 0
    text = (tmp_path / "DoraDeck.vbs").read_text(encoding="utf-8")
    assert "--launch --no-browser --port 8478" in text and str(lc.SCRIPT) in text
    assert text.rstrip().endswith(", 0, False")  # hidden window, logon does not wait
    assert lc.autostart(False, 8478, startup_dir=tmp_path, log=lambda _m: None) == 0
    assert not (tmp_path / "DoraDeck.vbs").exists()
    assert lc.autostart(False, 8478, startup_dir=tmp_path, log=lambda _m: None) == 0
