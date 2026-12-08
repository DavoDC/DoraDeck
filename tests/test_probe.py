"""probe: the read-only one-screen view. Every test runs offline (fixture, fake GET-only transport or a refused port).

Written before src/probe.py (TDD red). Nothing here reads the real config or the real cache or logs.
"""
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from io import BytesIO
from pathlib import Path

import pytest

import dreame_sched as ds
import dreame_write as dw
import probe

SRC = Path(__file__).resolve().parent.parent / "src"
FIXTURE = Path(__file__).parent / "fixtures" / "ha_state_sample.json"
NOW = datetime(2026, 12, 8, 12, 0)  # a Tuesday
SETTINGS = {"url": "http://127.0.0.1:1", "token": "test-token-XYZ-123", "entity": "vacuum.dora_l40"}


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    """Point probe's default dirs at empty temp folders so a test never reads the owner's cache or logs."""
    data = tmp_path / "data"
    cache = data / "cache"
    monkeypatch.setattr(probe, "DATA_DIR", data)
    monkeypatch.setattr(probe, "CACHE_DIR", cache)
    monkeypatch.setattr(ds, "load_settings", lambda *a, **k: dict(SETTINGS))
    return {"data": data, "cache": cache}


def task(time="13:00", days=("Tue",), enabled=True, invalid=False):
    return {"id": 1, "time": time, "days": list(days), "enabled": enabled, "invalid": invalid}


# --- next_fire: pure function, fixed now ---

def test_now_fixture_is_a_tuesday():
    assert NOW.strftime("%a") == "Tue"


def test_next_fire_same_day_later():
    assert probe.next_fire(task("13:00", ["Tue"]), NOW) == datetime(2026, 12, 8, 13, 0)


def test_next_fire_same_day_already_passed_goes_a_week_on():
    assert probe.next_fire(task("09:00", ["Tue"]), NOW) == datetime(2026, 12, 15, 9, 0)


def test_next_fire_time_equal_to_now_is_not_the_next_fire():
    assert probe.next_fire(task("12:00", ["Tue"]), NOW) == datetime(2026, 12, 15, 12, 0)


def test_next_fire_picks_the_nearest_listed_day():
    assert probe.next_fire(task("13:00", ["Mon", "Fri"]), NOW) == datetime(2026, 12, 11, 13, 0)


def test_next_fire_wraps_the_week_forward_to_monday():
    assert probe.next_fire(task("09:00", ["Mon"]), NOW) == datetime(2026, 12, 14, 9, 0)


def test_next_fire_wraps_from_saturday_night_to_sunday():
    sat_night = datetime(2026, 12, 12, 23, 0)
    assert sat_night.strftime("%a") == "Sat"
    assert probe.next_fire(task("08:00", ["Sun"]), sat_night) == datetime(2026, 12, 13, 8, 0)


def test_next_fire_disabled_is_none():
    assert probe.next_fire(task("13:00", ["Tue"], enabled=False), NOW) is None


def test_next_fire_invalid_is_none():
    assert probe.next_fire(task("13:00", ["Tue"], invalid=True), NOW) is None


def test_next_fire_no_days_is_none():
    assert probe.next_fire(task("13:00", []), NOW) is None


def test_next_fire_garbled_time_is_none():
    assert probe.next_fire(task("later", ["Tue"]), NOW) is None


# --- last send: send-log.log, tolerant of missing and garbled lines ---

SEND_LINE = ("{ts} boot 1c3f verified=True adds=['25-1-14:00-0010000-1-1-0-0-1124143363'] edits=[] deletes=[19] "
             "| before=17-1-13:00-1111111-1-1-0-0-1124208898 "
             "| sent=17-1-13:00-1111111-1-1-0-0-1124208898;25-1-14:00-0010000-1-1-0-0-1124143363 "
             "| read_back=17-1-13:00-1111111-1-1-0-0-1124208898 | missing=[] unexpected=[] changed=[]")


def test_last_send_missing_file_is_empty(tmp_path):
    assert probe.last_sends(tmp_path / "send-log.log") == {}


def test_last_send_keeps_the_latest_time_per_task(tmp_path):
    log = tmp_path / "send-log.log"
    log.write_text("\n".join([SEND_LINE.format(ts="2026-12-06 14:57:19"),
                             SEND_LINE.format(ts="2026-12-06 15:25:36")]) + "\n", encoding="utf-8")
    got = probe.last_sends(log)
    assert got[17] == "2026-12-06 15:25"
    assert got[25] == "2026-12-06 15:25"


def test_last_send_tolerates_garbled_lines(tmp_path):
    log = tmp_path / "send-log.log"
    log.write_text("\n".join(["", "\x00\x01 not a log line", "2026-13-99 bad timestamp sent=17-1-13:00-x",
                              "2026-12-06 14:57:19 boot no send section here",
                              SEND_LINE.format(ts="2026-12-06 14:57:19")]) + "\n", encoding="utf-8")
    assert probe.last_sends(log)[17] == "2026-12-06 14:57"


# --- log ages ---

def test_age_text_is_hours_and_minutes():
    assert probe.age_text(3 * 3600 + 12 * 60 + 59) == "3h12m"
    assert probe.age_text(45 * 60) == "45m"
    assert probe.age_text(-5) == "0m"


def test_log_ages_covers_logs_and_cache_and_skips_missing_dirs(tmp_path):
    data = tmp_path / "data"
    (data / "logs").mkdir(parents=True)
    (data / "cache").mkdir()
    old = NOW.timestamp() - (3 * 3600 + 12 * 60)
    for p in (data / "logs" / "send-log.log", data / "cache" / "state.json"):
        p.write_text("x", encoding="utf-8")
        os.utime(p, (old, old))
    ages = probe.log_ages(data, NOW)
    assert ages == {"logs/send-log.log": "3h12m", "cache/state.json": "3h12m"}


def test_missing_log_dir_is_tolerated(tmp_path, dirs):
    assert probe.log_ages(tmp_path / "nope", NOW) == {}
    model = probe.collect(SETTINGS, fixture=str(FIXTURE), cache_dir=dirs["cache"], data_dir=tmp_path / "nope", now=NOW)
    assert model["log_ages"] == {} and model["ok"] is True
    assert all(t["last_send"] is None for t in model["tasks"])


# --- the whole probe against the synthetic fixture ---

def test_text_shows_room_names_from_the_fixture(dirs):
    model = probe.collect(SETTINGS, fixture=str(FIXTURE), cache_dir=dirs["cache"], data_dir=dirs["data"], now=NOW)
    text = probe.render_text(model)
    assert "Zone A" in text and "Zone D" in text and "Zone C" in text
    assert "Room " not in text  # every fixture room has a name
    assert "fixture" in text
    assert "not exposed by the integration" in text


def test_fixture_source_and_offline_flag(dirs):
    model = probe.collect(SETTINGS, fixture=str(FIXTURE), cache_dir=dirs["cache"], data_dir=dirs["data"], now=NOW)
    assert model["source"] == "fixture" and model["offline"] is False and model["status"] == "ok"
    assert model["robot"]["name"] == "Dora L40" and model["robot"]["selected_map"] == "MapA"


def test_fixture_tasks_get_next_fire_and_names(dirs):
    model = probe.collect(SETTINGS, fixture=str(FIXTURE), cache_dir=dirs["cache"], data_dir=dirs["data"], now=NOW)
    by_id = {t["id"]: t for t in model["tasks"]}
    assert [r["name"] for r in by_id[5]["rooms"]] == ["Zone A", "Zone D"]
    assert by_id[11]["global"] is True
    assert model["next_fire"]["5"] == "2026-12-08T13:00:00"
    assert model["next_fire"]["12"] == "2026-12-13T14:00:00"  # Sunday task, now is Tuesday


def test_json_has_the_required_keys_and_parses(dirs, capsys):
    rc = probe.main(["--json", "--fixture", str(FIXTURE)])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    for key in ("offline", "tasks", "next_fire", "log_ages", "not_exposed"):
        assert key in out
    assert "Cleaning History" in out["not_exposed"]
    assert out["offline"] is False


def test_no_data_when_cache_missing_is_plain_and_exit_zero(dirs, monkeypatch, capsys):
    def refused(path, settings):
        raise OSError("refused (test)")
    monkeypatch.setattr(ds, "ha_get", refused)
    rc = probe.main([])
    out = capsys.readouterr().out
    assert rc == 0
    assert "no data" in out


def test_no_data_json_still_has_every_key(dirs, monkeypatch, capsys):
    monkeypatch.setattr(ds, "ha_get", lambda path, settings: (_ for _ in ()).throw(OSError("refused (test)")))
    rc = probe.main(["--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["status"] == "no data" and out["offline"] is True
    for key in ("offline", "tasks", "next_fire", "log_ages", "not_exposed"):
        assert key in out


def test_cache_fallback_is_offline_and_source_cache(dirs, monkeypatch):
    dirs["cache"].mkdir(parents=True)
    state = json.loads(FIXTURE.read_text(encoding="utf-8"))
    (dirs["cache"] / "state.json").write_text(json.dumps({"saved_at": "2026-12-08T11:32:11", "state": state}),
                                              encoding="utf-8")

    def refused(path, settings):
        raise OSError("refused (test)")
    monkeypatch.setattr(ds, "ha_get", refused)
    model = probe.collect(SETTINGS, cache_dir=dirs["cache"], data_dir=dirs["data"], now=NOW)
    assert model["source"] == "cache" and model["offline"] is True and model["status"] == "ok"
    assert model["tasks"]


def test_garbled_cache_counts_as_no_data(dirs):
    dirs["cache"].mkdir(parents=True)
    (dirs["cache"] / "state.json").write_text("{not json", encoding="utf-8")
    model = probe.collect(SETTINGS, fixture=None, cache_dir=dirs["cache"], data_dir=dirs["data"], now=NOW)
    assert model["status"] == "no data" and model["offline"] is True


# --- read-only proof: a transport that raises on any non-GET ---

class GetOnlyTransport:
    """Stands in for urllib.request.urlopen. Records every method; raises on anything but GET."""

    def __init__(self, body):
        self.methods = []
        self.body = body

    def __call__(self, req, timeout=None):
        method = req.get_method()
        self.methods.append(method)
        if method != "GET":
            raise AssertionError(f"non-GET request blocked: {method}")
        return _Resp(self.body)


class _Resp(BytesIO):
    def __init__(self, body):
        super().__init__(body)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_fixture_probe_touches_no_transport_and_no_write_path(dirs, monkeypatch, capsys):
    transport = GetOnlyTransport(b"{}")
    monkeypatch.setattr(ds.urllib.request, "urlopen", transport)
    monkeypatch.setattr(dw.ContainerTransport, "read", lambda self: (_ for _ in ()).throw(AssertionError("read")))
    monkeypatch.setattr(dw.ContainerTransport, "_run", lambda self, mode, value=None: (_ for _ in ()).throw(AssertionError("docker")))
    rc = probe.main(["--json", "--fixture", str(FIXTURE)])
    assert rc == 0
    assert transport.methods == []
    assert json.loads(capsys.readouterr().out)["source"] == "fixture"


def test_live_path_makes_only_get_calls(dirs, monkeypatch):
    transport = GetOnlyTransport(FIXTURE.read_bytes())
    monkeypatch.setattr(ds.urllib.request, "urlopen", transport)
    model = probe.collect(SETTINGS, cache_dir=dirs["cache"], data_dir=dirs["data"], now=NOW)
    assert transport.methods == ["GET"]
    assert model["source"] == "live" and model["offline"] is False and model["tasks"]
    assert (dirs["cache"] / "state.json").exists()  # a live read refreshes the cache, nothing else is written


# --- the dreame_sched verb and the standalone script ---

def test_dreame_sched_probe_verb_dispatches_to_probe(dirs, capsys):
    rc = ds.main(["dreame_sched.py", "probe", "--json", "--fixture", str(FIXTURE)])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["tasks"]


def test_probe_runs_standalone_on_the_fixture():
    proc = subprocess.run([sys.executable, str(SRC / "probe.py"), "--json", "--fixture", str(FIXTURE)],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["source"] == "fixture"


# --- --all: every robot attribute (GET only, catch-all so nothing is dropped) ---

ATTR_HEADERS = ("ACTIVITY", "ALERTS", "CONSUMABLES AND STATS", "SCHEDULE-RELATED", "MAPS", "LISTS",
                "TIMESTAMPS", "CONFIG", "OTHER")


def fixture_attrs():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["attributes"]


def category_of(out, key):
    """The section header above the line that shows `key=` in the --all text, or None."""
    header = None
    for line in out.splitlines():
        if line in ATTR_HEADERS:
            header = line
        elif re.match(rf"\s+{re.escape(key)}=", line):
            return header
    return None


def test_all_text_shows_every_fixture_attribute(dirs, capsys):
    rc = probe.main(["--all", "--fixture", str(FIXTURE)])
    out = capsys.readouterr().out
    assert rc == 0
    for key in fixture_attrs():
        assert re.search(rf"^\s+{re.escape(key)}=", out, re.M), key
    assert "decoded above, " in out and " chars" in out  # the big schedule string is not dumped


def test_all_json_has_every_attribute_except_schedule(dirs, capsys):
    rc = probe.main(["--all", "--json", "--fixture", str(FIXTURE)])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["all_attributes"] == {k: v for k, v in fixture_attrs().items() if k != "schedule"}


def test_unknown_attribute_lands_in_other(dirs, tmp_path, capsys):
    state = json.loads(FIXTURE.read_text(encoding="utf-8"))
    state["attributes"]["zz_future_flag"] = {"mode": "new"}  # a non-scalar no category names
    path = tmp_path / "state.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    probe.main(["--all", "--json", "--fixture", str(path)])
    assert json.loads(capsys.readouterr().out)["all_attributes"]["zz_future_flag"] == {"mode": "new"}
    probe.main(["--all", "--fixture", str(path)])
    assert category_of(capsys.readouterr().out, "zz_future_flag") == "OTHER"


def test_all_makes_only_get_calls(dirs, monkeypatch, capsys):
    transport = GetOnlyTransport(FIXTURE.read_bytes())
    monkeypatch.setattr(ds.urllib.request, "urlopen", transport)
    rc = probe.main(["--all", "--json"])
    assert rc == 0
    assert transport.methods == ["GET"]
    assert json.loads(capsys.readouterr().out)["all_attributes"]


def test_default_output_has_no_all_section(dirs, capsys):
    probe.main(["--fixture", str(FIXTURE)])
    assert "all attributes" not in capsys.readouterr().out
    probe.main(["--json", "--fixture", str(FIXTURE)])
    assert "all_attributes" not in json.loads(capsys.readouterr().out)


def test_all_groups_each_attribute_under_its_category(dirs, capsys):
    probe.main(["--all", "--fixture", str(FIXTURE)])
    out = capsys.readouterr().out
    expected = {"running": "ACTIVITY", "has_error": "ALERTS", "mop_pad_left": "CONSUMABLES AND STATS",
                "total_cleaning_time": "CONSUMABLES AND STATS", "scheduled_clean": "SCHEDULE-RELATED",
                "off_peak_charging_start": "SCHEDULE-RELATED", "schedule": "SCHEDULE-RELATED",
                "maps": "MAPS", "capabilities": "LISTS", "last_updated_time": "TIMESTAMPS",
                "cleaning_mode": "CONFIG", "rooms": "OTHER"}
    for key, header in expected.items():
        assert category_of(out, key) == header, key


def test_all_truncates_long_lists_and_shows_full_length(dirs, tmp_path, capsys):
    state = json.loads(FIXTURE.read_text(encoding="utf-8"))
    state["attributes"]["capabilities"] = ["x" * 50] * 6
    path = tmp_path / "state.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    probe.main(["--all", "--width", "400", "--fixture", str(path)])
    line = next(ln for ln in capsys.readouterr().out.splitlines() if ln.lstrip().startswith("capabilities="))
    assert "full length" in line and len(line) < 260


# --- slice 1: --audit, --width, --brief, paths from the file location ---

def run_main(argv, capsys):
    """probe.main with argparse's SystemExit turned into a return code, so a missing flag fails as an assert."""
    try:
        rc = probe.main(argv)
    except SystemExit as e:
        rc = e.code
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def test_audit_clean_fixture_prints_audit_ok_and_exits_zero(dirs, capsys):
    rc, out, err = run_main(["--audit", "--fixture", str(FIXTURE)], capsys)
    assert rc == 0, out + err
    assert out.strip() == "audit ok"


def test_audit_doctored_model_exits_one_and_names_each_gap(dirs, monkeypatch, capsys):
    real_collect = probe.collect

    def doctored(*args, **kwargs):
        model = real_collect(*args, **kwargs)
        model["tasks"] = [t for t in model["tasks"] if t["id"] != 5]  # schedule task 5 dropped from probe tasks
        model["all_attributes"].pop("mop_pad_left")  # a raw attribute dropped from probe output
        renamed = next(r for t in model["tasks"] for r in t["rooms"])
        renamed["name"] = "Wrong Name"  # a room name that disagrees with the selected map
        return model

    monkeypatch.setattr(probe, "collect", doctored)
    rc, out, err = run_main(["--audit", "--fixture", str(FIXTURE)], capsys)
    assert rc == 1, out + err
    assert "task 5 missing from probe tasks" in out
    assert "attribute missing from probe output: mop_pad_left" in out
    assert "Wrong Name" in out
    assert "audit ok" not in out


def test_audit_runs_from_another_directory(tmp_path):
    proc = subprocess.run([sys.executable, str(SRC / "probe.py"), "--audit", "--fixture", str(FIXTURE)],
                          cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip() == "audit ok"


def test_json_runs_from_another_directory(tmp_path):
    proc = subprocess.run([sys.executable, str(SRC / "probe.py"), "--json", "--fixture", str(FIXTURE)],
                          cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["source"] == "fixture"


def test_width_truncates_every_text_line(dirs, capsys):
    rc, out, err = run_main(["--all", "--width", "60", "--fixture", str(FIXTURE)], capsys)
    assert rc == 0, err
    lines = out.splitlines()
    assert lines and all(len(ln) <= 60 for ln in lines), [len(ln) for ln in lines]


def test_brief_is_one_status_line(dirs, capsys):
    rc, out, err = run_main(["--brief", "--fixture", str(FIXTURE)], capsys)
    assert rc == 0, err
    assert len(out.strip().splitlines()) == 1, out
    assert re.fullmatch(r"robot ONLINE \| state .+ \| battery .+ \| tasks \d+ \| next fire .+", out.strip()), out


# --- slice 2: read budget. Default reads use data/cache/state.json for 30 s; --live forces the one GET ---

def test_three_runs_within_30s_make_one_get(dirs, monkeypatch, capsys):
    transport = GetOnlyTransport(FIXTURE.read_bytes())
    monkeypatch.setattr(ds.urllib.request, "urlopen", transport)
    sources = []
    for _ in range(3):
        rc, out, err = run_main(["--json"], capsys)
        assert rc == 0, err
        sources.append(json.loads(out)["source"])
    assert transport.methods == ["GET"], transport.methods
    assert sources == ["live", "cache", "cache"]
    rc, out, err = run_main(["--json", "--live"], capsys)
    assert rc == 0, err
    assert json.loads(out)["source"] == "live"
    assert transport.methods == ["GET", "GET"], transport.methods


def test_stale_cache_is_refreshed_with_one_get(dirs, monkeypatch, capsys):
    dirs["cache"].mkdir(parents=True)
    path = dirs["cache"] / "state.json"
    path.write_text(json.dumps({"saved_at": "2026-12-08T11:00:00", "state": json.loads(FIXTURE.read_text(encoding="utf-8"))}),
                    encoding="utf-8")
    old = datetime.now().timestamp() - 60
    os.utime(path, (old, old))
    transport = GetOnlyTransport(FIXTURE.read_bytes())
    monkeypatch.setattr(ds.urllib.request, "urlopen", transport)
    rc, out, err = run_main(["--json"], capsys)
    assert rc == 0, err
    assert json.loads(out)["source"] == "live"
    assert transport.methods == ["GET"], transport.methods


def test_fixture_reads_never_touch_the_cache(dirs, capsys):
    rc, out, err = run_main(["--json", "--fixture", str(FIXTURE)], capsys)
    assert rc == 0, err
    assert not (dirs["cache"] / "state.json").exists()
