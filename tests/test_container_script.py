"""The writer copies no file into the Home Assistant container: each action is one docker exec.

The script text rides in the -c argument, so no container path exists at all.
Transport is faked here (subprocess.run is replaced); no docker, no robot, no network."""
import json

import dreame_write as w

ROBOT_VALUE = "13-1-16:00-0001000-1-1-0-0-1124143364"


def test_read_sync_and_delete_each_run_one_exec_with_no_copy_and_no_tmp_path(monkeypatch):
    calls = []
    stdout_for_mode = {
        "read": json.dumps([{"value": ROBOT_VALUE}]),  # read returns the robot's stored value
        "delete": "",
        "sync": json.dumps({"read": ROBOT_VALUE, "deleted": [42]}),  # sync's last line is the read-back
    }

    class Done:
        returncode, stderr = 0, ""

        def __init__(self, stdout):
            self.stdout = stdout

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        return Done(stdout_for_mode[cmd[-1]])  # _run always puts the mode last in argv
    monkeypatch.setattr(w.subprocess, "run", fake_run)
    monkeypatch.setattr(w.ContainerTransport, "ENABLED", True)
    t = w.ContainerTransport()

    assert t.read() == ROBOT_VALUE
    t.delete(42)
    assert t.sync([42], ROBOT_VALUE) == ROBOT_VALUE

    assert [c[-1] for c in calls] == ["read", "delete", "sync"], "one call per action, in order"
    for cmd in calls:
        assert cmd[:3] == ["docker", "exec", "-i"], cmd[:3]
        assert "cp" not in cmd, "no docker cp: nothing is copied into the container"
        assert not any("/tmp" in a for a in cmd), "no container /tmp path is named"


def _load_container_script():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "scripts" / "ha_container_write.py"
    spec = importlib.util.spec_from_file_location("ha_container_write", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _NoValueProto:
    """Stands in for the robot link: the read-back entry has no 'value' key."""
    def connect(self):
        return True

    def set_property(self, siid, piid, value):
        return {"code": 0}

    def get_properties(self, params):
        return [{"did": params[0]["did"], "siid": 8, "piid": 2, "code": 0}]


def test_sync_read_back_without_value_is_a_plain_mismatch(monkeypatch, capsys):
    import io
    import json
    mod = _load_container_script()
    monkeypatch.setattr(mod, "entry_data", lambda: {"host": "x", "token": "y"})
    monkeypatch.setattr(mod, "make_protocol", lambda data: _NoValueProto())
    monkeypatch.setattr(mod.sys, "stdin", io.StringIO(json.dumps({"delete": [], "write": "13-1-16:00-0001000-1-1-0-0-1124143364"})))
    rc = mod.main(["ha_container_write.py", "sync"])
    out = capsys.readouterr().out
    assert rc == 1, "a read-back with no value must count as a mismatch"
    assert "Traceback" not in out and "KeyError" not in out, out
    assert "no value" in out.lower() and "mismatch" in out.lower(), out
