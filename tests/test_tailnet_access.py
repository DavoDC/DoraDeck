"""TAIL-3 tests: tailnet serve apply/status/remove, run against a fake tailscale runner (no real CLI, no network).

The fake answers only `status --json` and `serve ...`; every call is recorded so the tests can assert that
no call ever contains `funnel` or `reset`, and that apply never repeats a serve command on an existing mapping.
"""
import json
import subprocess

import pytest

import tailnet_access as ta

PORT = 8478
BACKEND = f"http://127.0.0.1:{PORT}"
HOST = "example.ts.net"  # placeholder: real tailnet names never go in tracked files
NO_SERVE = "No serve config\n"
MAPPED_TEXT = f"http://{HOST}:{PORT} (tailnet only)\n|-- / proxy {BACKEND}\n"
STATUS = {
    "Self": {"DNSName": f"raphael.{HOST}."},
    "CurrentTailnet": {"Name": HOST, "MagicDNSSuffix": HOST},
}


class FakeTailscale:
    """Stands in for subprocess.run([tailscale, ...]). Holds one serve mapping in memory."""

    def __init__(self, serve_text=NO_SERVE, status=STATUS, deny_serve=False):
        self.serve_text = serve_text
        self.status = status
        self.deny_serve = deny_serve
        self.calls = []

    def __call__(self, cmd, **kwargs):
        args = list(cmd[1:])
        self.calls.append(args)
        if args == ["status", "--json"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps(self.status), "")
        if args == ["serve", "status"]:
            return subprocess.CompletedProcess(cmd, 0, self.serve_text, "")
        if self.deny_serve and args[0] == "serve":
            return subprocess.CompletedProcess(cmd, 1, "", "Access is denied. Run as administrator.\n")
        if args == ["serve", "--bg", f"--http={PORT}", BACKEND]:
            self.serve_text = MAPPED_TEXT
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if args == ["serve", f"--http={PORT}", "off"]:
            self.serve_text = NO_SERVE
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 1, "", f"fake tailscale: unexpected call {args}")

    def serve_calls(self):
        return [c for c in self.calls if c and c[0] == "serve" and c != ["serve", "status"]]


@pytest.fixture(autouse=True)
def no_config(tmp_path, monkeypatch):
    """By default there is no config/tailnet.json, so the expected-tailnet preflight is skipped."""
    monkeypatch.setattr(ta, "CONFIG_PATH", tmp_path / "tailnet.json")
    monkeypatch.setattr(ta, "find_tailscale", lambda: "tailscale")


def use(monkeypatch, fake):
    monkeypatch.setattr(ta.subprocess, "run", fake)
    return fake


def test_apply_on_empty_sets_the_mapping_once_and_verifies(monkeypatch, capsys):
    fake = use(monkeypatch, FakeTailscale())
    assert ta.run_action("apply") == ta.EXIT_OK
    assert fake.serve_calls() == [["serve", "--bg", f"--http={PORT}", BACKEND]]
    assert fake.serve_text == MAPPED_TEXT
    assert "Applied and verified." in capsys.readouterr().out


def test_apply_when_present_runs_no_second_serve_command(monkeypatch, capsys):
    fake = use(monkeypatch, FakeTailscale(serve_text=MAPPED_TEXT))
    assert ta.run_action("apply") == ta.EXIT_OK
    assert fake.serve_calls() == []
    assert "already set up" in capsys.readouterr().out


def test_apply_twice_is_idempotent(monkeypatch):
    fake = use(monkeypatch, FakeTailscale())
    assert ta.run_action("apply") == ta.EXIT_OK
    assert ta.run_action("apply") == ta.EXIT_OK
    assert len(fake.serve_calls()) == 1


def test_remove_clears_an_existing_mapping(monkeypatch, capsys):
    fake = use(monkeypatch, FakeTailscale(serve_text=MAPPED_TEXT))
    assert ta.run_action("remove") == ta.EXIT_OK
    assert fake.serve_calls() == [["serve", f"--http={PORT}", "off"]]
    assert fake.serve_text == NO_SERVE
    assert "Removed and verified" in capsys.readouterr().out


def test_remove_when_absent_changes_nothing(monkeypatch, capsys):
    fake = use(monkeypatch, FakeTailscale())
    assert ta.run_action("remove") == ta.EXIT_OK
    assert fake.serve_calls() == []
    assert "already removed" in capsys.readouterr().out


def test_admin_needed_prints_the_message_and_exits_non_zero_without_elevating(monkeypatch, capsys):
    fake = use(monkeypatch, FakeTailscale(deny_serve=True))
    assert ta.run_action("apply") == ta.EXIT_DENIED == 2
    out = capsys.readouterr().out
    assert "needs an administrator" in out and "Nothing was changed" in out
    assert len(fake.serve_calls()) == 1  # one refused attempt, never retried elevated
    assert all(not any(w in " ".join(c).lower() for w in ("runas", "start-process")) for c in fake.calls)


def test_no_call_ever_contains_funnel_or_reset(monkeypatch):
    fake = use(monkeypatch, FakeTailscale())
    ta.run_action("status")
    ta.run_action("apply")
    ta.run_action("status")
    ta.run_action("remove")
    ta.run_action("status")
    assert fake.calls, "the fake saw no calls, so the assertion would prove nothing"
    for call in fake.calls:
        joined = " ".join(call).lower()
        assert "funnel" not in joined and "reset" not in joined, call


def test_run_ts_refuses_funnel_reset_and_other_subcommands(monkeypatch):
    fake = use(monkeypatch, FakeTailscale())
    for args in (["funnel", "--bg", "8478"], ["serve", "reset"], ["funnel", "reset"], ["up"], []):
        with pytest.raises(ValueError):
            ta.run_ts("tailscale", args)
    assert fake.calls == []


def test_status_reports_set_up_and_unknown_exit_codes(monkeypatch):
    use(monkeypatch, FakeTailscale(serve_text=MAPPED_TEXT))
    assert ta.run_action("status") == ta.EXIT_OK
    use(monkeypatch, FakeTailscale(serve_text="garbage with no listeners\n"))
    assert ta.run_action("status") == ta.EXIT_FAILED


def test_parse_serve_status_recognises_ours_and_conflicts():
    assert ta.parse_serve_status(NO_SERVE, PORT) == ta.ABSENT
    assert ta.parse_serve_status(MAPPED_TEXT, PORT) == ta.MAPPED
    funnel = MAPPED_TEXT.replace("(tailnet only)", "(Funnel on)")
    assert ta.parse_serve_status(funnel, PORT) == ta.CONFLICT
    other_target = f"http://{HOST}:{PORT} (tailnet only)\n|-- / proxy http://127.0.0.1:9999\n"
    assert ta.parse_serve_status(other_target, PORT) == ta.CONFLICT


def test_apply_refuses_when_the_tailnet_is_not_the_expected_one(monkeypatch, tmp_path, capsys):
    cfg = tmp_path / "tailnet.json"
    cfg.write_text(json.dumps({"expected_tailnet": "someone-else.ts.net"}), encoding="utf-8")
    monkeypatch.setattr(ta, "CONFIG_PATH", cfg)
    fake = use(monkeypatch, FakeTailscale())
    assert ta.run_action("apply") == ta.EXIT_FAILED
    assert fake.serve_calls() == []
    assert "expected" in capsys.readouterr().out.lower()


def test_apply_proceeds_when_the_expected_tailnet_matches(monkeypatch, tmp_path):
    cfg = tmp_path / "tailnet.json"
    cfg.write_text(json.dumps({"expected_tailnet": HOST.upper() + "."}), encoding="utf-8")
    monkeypatch.setattr(ta, "CONFIG_PATH", cfg)
    fake = use(monkeypatch, FakeTailscale())
    assert ta.run_action("apply") == ta.EXIT_OK
    assert len(fake.serve_calls()) == 1


def test_apply_fails_closed_on_an_unreadable_expected_tailnet_config(monkeypatch, tmp_path):
    cfg = tmp_path / "tailnet.json"
    cfg.write_text("{ not json", encoding="utf-8")
    monkeypatch.setattr(ta, "CONFIG_PATH", cfg)
    fake = use(monkeypatch, FakeTailscale())
    assert ta.run_action("apply") == ta.EXIT_FAILED
    assert fake.serve_calls() == []


def test_cli_status_returns_an_exit_code(monkeypatch):
    use(monkeypatch, FakeTailscale())
    assert ta.main(["status"]) == ta.EXIT_OK


# init: write the gitignored allowlist from the active profile's own login, never printing it
OWNER = "owner@example.com"
INIT_STATUS = {**STATUS, "Self": {**STATUS["Self"], "UserID": 7}, "User": {"7": {"LoginName": OWNER}}}


def test_init_writes_the_own_login_and_never_prints_it(monkeypatch, capsys):
    use(monkeypatch, FakeTailscale(status=INIT_STATUS))
    assert ta.run_action("init") == ta.EXIT_OK
    assert json.loads(ta.CONFIG_PATH.read_text(encoding="utf-8")) == {"allowed_logins": [OWNER]}
    assert OWNER not in capsys.readouterr().out


def test_init_never_overwrites_an_existing_file(monkeypatch):
    ta.CONFIG_PATH.write_text('{"allowed_logins": ["keep@example.com"]}', encoding="utf-8")
    use(monkeypatch, FakeTailscale(status=INIT_STATUS))
    assert ta.run_action("init") == ta.EXIT_OK
    assert "keep@example.com" in ta.CONFIG_PATH.read_text(encoding="utf-8")


@pytest.mark.parametrize("status", [STATUS, {**INIT_STATUS, "User": {"7": {"LoginName": "tagged-devices"}}}])
def test_init_refuses_without_an_email_login_and_writes_nothing(monkeypatch, status):
    use(monkeypatch, FakeTailscale(status=status))
    assert ta.run_action("init") == ta.EXIT_FAILED
    assert not ta.CONFIG_PATH.exists()
