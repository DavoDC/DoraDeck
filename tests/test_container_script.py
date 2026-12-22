"""The container script must not sit at a fixed, guessable path inside the Home Assistant container.

Transport is faked here (subprocess.run is replaced); no docker, no robot, no network."""
import re

import dreame_write as w

FIXED = "/tmp/ha_container_write.py"


def _tmp_paths(cmds):
    """Every container-side /tmp/ path the docker calls mention (docker cp destination or exec argument)."""
    return {a.split(":", 1)[-1] for cmd in cmds for a in cmd if "/tmp/" in a}


def test_each_call_uses_a_fresh_unguessable_container_path(monkeypatch):
    calls = []

    class Done:
        returncode, stdout, stderr = 0, "", ""

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        return Done()
    monkeypatch.setattr(w.subprocess, "run", fake_run)
    monkeypatch.setattr(w.ContainerTransport, "ENABLED", True)
    t = w.ContainerTransport()

    t.send("13-1-16:00-0001000-1-1-0-0-1124143364")
    first = _tmp_paths(calls)
    calls.clear()
    t.send("20-1-13:00-0100000-1-1-0-0-1124143369")
    second = _tmp_paths(calls)

    everything = first | second
    assert first and second, "the transport never named a container path"
    assert not any(FIXED in p for p in everything), f"fixed path used: {sorted(everything)}"
    assert all(re.fullmatch(r"/tmp/ha_container_write_[0-9a-f]{32}\.py", p) for p in everything), sorted(everything)
    assert first != second, "two calls shared one container path"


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
