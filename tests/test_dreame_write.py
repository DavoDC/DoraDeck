"""The gated writer: refuses unless the owner approved the exact string. Transport is always faked here."""
from pathlib import Path

import pytest

import dreame_write as w

EXISTING = "5-1-13:00-1111111-1-1-0-0-1124208898,1124208907;12-1-14:00-1000000-1-1-0-0-1124143370"
NEW = "20-1-13:00-0100000-1-1-0-0-1124143369"


class FakeTransport:
    def __init__(self, after):
        self.sent = []
        self.after = after

    def send(self, value):
        self.sent.append(value)

    def read(self):
        return self.after


def approve(tmp_path, *strings):
    f = tmp_path / "WRITE_APPROVED"
    f.write_text("\n".join(strings) + "\n", encoding="utf-8")
    return f


def test_merge_appends_one_task():
    assert w.merge(EXISTING, NEW) == EXISTING + ";" + NEW


def test_merge_into_empty_schedule():
    assert w.merge("", NEW) == NEW


def test_merge_refuses_duplicate_id():
    with pytest.raises(w.WriteRefused, match="id 12"):
        w.merge(EXISTING, "12-1-13:00-0100000-1-1-0-0-1124143369")


def test_merge_refuses_malformed_task():
    with pytest.raises(w.WriteRefused):
        w.merge(EXISTING, "20-1-1300-0100000")


def test_no_approval_file_refuses_before_any_send(tmp_path):
    t = FakeTransport(EXISTING + ";" + NEW)
    with pytest.raises(w.WriteRefused, match="approval"):
        w.apply_task(NEW, EXISTING, t, approval_file=tmp_path / "missing", snapshot_dir=tmp_path)
    assert t.sent == []


def test_unapproved_string_refuses(tmp_path):
    t = FakeTransport("")
    f = approve(tmp_path, "21-1-13:00-0100000-1-1-0-0-1")
    with pytest.raises(w.WriteRefused, match="not in the approval"):
        w.apply_task(NEW, EXISTING, t, approval_file=f, snapshot_dir=tmp_path)
    assert t.sent == []


def test_approved_write_sends_merged_value_snapshots_and_verifies(tmp_path):
    merged = w.merge(EXISTING, NEW)
    t = FakeTransport(merged)
    f = approve(tmp_path, NEW)
    result = w.apply_task(NEW, EXISTING, t, approval_file=f, snapshot_dir=tmp_path)
    assert t.sent == [merged]
    assert result["verified"] is True
    snaps = list(tmp_path.glob("snapshot-*.txt"))
    assert len(snaps) == 1 and snaps[0].read_text(encoding="utf-8").strip() == EXISTING


def test_readback_mismatch_is_reported_not_hidden(tmp_path):
    t = FakeTransport(EXISTING)
    f = approve(tmp_path, NEW)
    result = w.apply_task(NEW, EXISTING, t, approval_file=f, snapshot_dir=tmp_path)
    assert result["verified"] is False


def test_one_task_only_per_call(tmp_path):
    t = FakeTransport("")
    f = approve(tmp_path, NEW)
    with pytest.raises(w.WriteRefused, match="one task"):
        w.apply_task(NEW + ";" + NEW, EXISTING, t, approval_file=f, snapshot_dir=tmp_path)


def test_a_disabled_transport_refuses_before_running_docker(monkeypatch):
    monkeypatch.setattr(w.ContainerTransport, "ENABLED", False)
    with pytest.raises(w.WriteRefused, match="transport"):
        w.ContainerTransport().send("x")


def test_an_off_task_is_rewritten_as_state_zero_not_two():
    t = w.ds.parse_schedule("11-0-14:00-0100000-1-0-0-0-0")
    assert t[0]["enabled"] is False
    assert w._raw(t[0]).startswith("11-0-14:00")


def test_raw_rebuilds_live_strings_from_the_ha_attribute():
    import json
    from pathlib import Path
    st = json.loads((Path(__file__).parent / "fixtures" / "ha_state_sample.json").read_text(encoding="utf-8"))
    tasks = w.ds.tasks_from_attribute(st["attributes"]["schedule"])
    raws = {t["id"]: w._raw(t) for t in tasks}
    assert raws[12] == "12-1-14:00-1000000-1-1-0-0-1124143370"
    assert raws[5] == "5-1-13:00-1111111-1-1-0-0-1124208898,1124208907"


def test_web_never_imports_the_writer():
    from pathlib import Path
    src = (Path(__file__).parent.parent / "src" / "doradeck_web.py").read_text(encoding="utf-8")
    assert "dreame_write" not in src


# --- apply_changes: UI-driven adds and deletes (the click is the approval, the gates stay) ---

class FakeTransport2(FakeTransport):
    def __init__(self, after):
        super().__init__(after)
        self.deleted = []

    def delete(self, task_id):
        self.deleted.append(task_id)


MIXED = ("5-0-13:00-1111111-1-1-0-0-1124208898;6-1-13:10-0100000-1-1-0-0-1124143370;"
         "7-2-13:20-0010000-1-1-0-0-1124143369;8-3-13:30-0001000-1-1-0-0-1124143369")


def test_untouched_tasks_are_sent_exactly_as_stored_states_0_to_3(tmp_path):
    """An add must not rewrite the tasks the user did not touch: states 2 and 3 went out as 1 and 0 before."""
    t = FakeTransport2(MIXED + ";" + NEW)
    r = w.apply_changes([NEW], [], MIXED, t, snapshot_dir=tmp_path, delete_mode="omit")
    assert t.sent == [MIXED + ";" + NEW]
    assert r["verified"] is True


def test_an_edited_task_is_rebuilt_and_the_rest_stay_verbatim(tmp_path):
    old6 = "6-1-13:10-0100000-1-1-0-0-1124143370"
    edited = "6-1-14:00-0100000-1-1-0-0-1124143370"
    t = FakeTransport2(MIXED.replace(old6, edited))
    w.apply_changes([], [], MIXED, t, snapshot_dir=tmp_path, replace_tasks=[edited], delete_mode="omit")
    assert t.sent == [MIXED.replace(old6, edited)]


def test_apply_changes_adds_then_deletes_snapshots_and_verifies(tmp_path):
    expected_after = "12-1-14:00-1000000-1-1-0-0-1124143370" + ";" + NEW
    t = FakeTransport2(expected_after)
    r = w.apply_changes([NEW], [5], EXISTING, t, snapshot_dir=tmp_path, delete_mode="action")
    assert t.sent == [expected_after] and t.deleted == [5]  # the write no longer carries the deleted task
    assert r["verified"] is True
    assert len(list(tmp_path.glob("snapshot-*.txt"))) == 1


def test_apply_changes_refuses_delete_of_unknown_id_before_any_send(tmp_path):
    t = FakeTransport2("")
    with pytest.raises(w.WriteRefused, match="999"):
        w.apply_changes([NEW], [999], EXISTING, t, snapshot_dir=tmp_path)
    assert t.sent == [] and t.deleted == []


def test_apply_changes_refuses_empty_change(tmp_path):
    with pytest.raises(w.WriteRefused, match="nothing"):
        w.apply_changes([], [], EXISTING, FakeTransport2(""), snapshot_dir=tmp_path)


def test_apply_changes_mismatch_reported(tmp_path):
    t = FakeTransport2(EXISTING)
    r = w.apply_changes([NEW], [], EXISTING, t, snapshot_dir=tmp_path)
    assert r["verified"] is False


def test_apply_changes_stops_if_a_send_fails_and_says_so_in_plain_words(tmp_path):
    class Boom(FakeTransport2):
        def send(self, value):
            raise RuntimeError("cloud said no")
    t = Boom("")
    with pytest.raises(w.WriteRefused, match="may already be deleted"):
        w.apply_changes([NEW], [5], EXISTING, t, snapshot_dir=tmp_path, delete_mode="action")
    assert t.deleted == [5]  # deletes run first, so they are done when the send fails


def test_action_mode_deletes_before_the_write_so_the_cap_has_room(tmp_path):
    order = []

    class Seq(FakeTransport2):
        def delete(self, task_id):
            order.append(("delete", task_id))

        def send(self, value):
            order.append(("send", value))
    t = Seq(NEW)
    r = w.apply_changes([NEW], [5, 12], EXISTING, t, snapshot_dir=tmp_path, delete_mode="action")
    assert order == [("delete", 5), ("delete", 12), ("send", NEW)]
    assert r["verified"] is True and r["sent"] == NEW and r["missing"] == [] and r["unexpected"] == []


# --- edit in place and delete by omission: one whole-list write, no delete action needed ---

REPLACED = "12-1-13:00-1000000-1-1-0-0-1124143369"


def test_replace_in_place_keeps_id_and_sends_one_write(tmp_path):
    after = "5-1-13:00-1111111-1-1-0-0-1124208898,1124208907;" + REPLACED
    t = FakeTransport2(after)
    r = w.apply_changes([], [], EXISTING, t, snapshot_dir=tmp_path, replace_tasks=[REPLACED])
    assert t.sent == [after] and t.deleted == []
    assert r["verified"] is True


def test_replace_refuses_an_id_not_on_the_robot(tmp_path):
    t = FakeTransport2("")
    with pytest.raises(w.WriteRefused, match="99"):
        w.apply_changes([], [], EXISTING, t, snapshot_dir=tmp_path,
                        replace_tasks=["99-1-13:00-1000000-1-1-0-0-1124143369"])
    assert t.sent == []


def test_delete_by_omission_is_one_write_without_the_delete_action(tmp_path):
    t = FakeTransport2("12-1-14:00-1000000-1-1-0-0-1124143370")
    r = w.apply_changes([], [5], EXISTING, t, snapshot_dir=tmp_path)
    assert t.sent == ["12-1-14:00-1000000-1-1-0-0-1124143370"] and t.deleted == []
    assert r["verified"] is True


def test_omitting_every_task_is_refused(tmp_path):
    t = FakeTransport2("")
    with pytest.raises(w.WriteRefused, match="every task"):
        w.apply_changes([], [5, 12], EXISTING, t, snapshot_dir=tmp_path)
    assert t.sent == []


def test_container_script_logs_in_before_connect_in_every_mode():
    # Found live 2026-12-05: connect() before a login returns None, leaves the regional host unset and
    # every request 404s ("Cloud unreachable"). Each mode must go through connect_ready, never bare connect.
    src = (Path(__file__).parent.parent / "scripts" / "ha_container_write.py").read_text(encoding="utf-8")
    assert src.count("        connect_ready(proto)") == 5  # the def line has no leading indent
    assert "proto.connect()" in src and src.count("proto.connect()") == 1  # only inside connect_ready
    assert "cloud.login()" in src and "return 0 if result else 1" in src


class BrokenTransport(FakeTransport2):
    def send(self, value):
        raise RuntimeError("robot script exit 1: connect failed: Cloud unreachable | CalledProcessError")


def test_a_failed_send_shows_plain_words_and_keeps_the_technical_text_for_the_log(tmp_path):
    # Owner request 2026-12-05: error messages must never be cryptic in the UI; detail belongs in the log.
    with pytest.raises(w.WriteRefused) as ex:
        w.apply_changes([NEW], [], EXISTING, BrokenTransport(""), snapshot_dir=tmp_path)
    shown = str(ex.value)
    assert "Dreame cloud" in shown and "nothing was written" in shown
    for jargon in ("CalledProcessError", "exit 1", "Traceback", "docker", "RuntimeError"):
        assert jargon not in shown
    assert "RuntimeError" in ex.value.detail and "Cloud unreachable" in ex.value.detail
    assert list(tmp_path.glob("snapshot-*.txt")), "the snapshot is still taken first"


def test_the_docker_exec_keeps_stdin_open_so_the_value_reaches_the_script(monkeypatch):
    # Found live 2026-12-05: without -i the script read an empty value and refused ("empty value refused").
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["input"] = cmd, kw.get("input")

        class Done:
            returncode, stdout, stderr = 0, "", ""
        return Done()
    monkeypatch.setattr(w.subprocess, "run", fake_run)
    monkeypatch.setattr(w.ContainerTransport, "ENABLED", True)
    w.ContainerTransport().send("13-1-16:00-0001000-1-1-0-0-1124143364")
    assert "-i" in seen["cmd"] and seen["input"] == "13-1-16:00-0001000-1-1-0-0-1124143364"


def test_one_docker_exec_per_action_and_the_script_goes_in_as_argv_not_a_copy(monkeypatch):
    # The script text rides in the -c argument: no docker cp, no temp file, stdin stays free for the value.
    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw.get("input")))

        class Done:
            returncode, stdout, stderr = 0, "", ""
        return Done()
    monkeypatch.setattr(w.subprocess, "run", fake_run)
    monkeypatch.setattr(w.ContainerTransport, "ENABLED", True)
    w.ContainerTransport().delete(42)
    assert len(calls) == 1, calls
    cmd, value = calls[0]
    assert cmd[:3] == ["docker", "exec", "-i"] and "cp" not in cmd
    assert cmd[3:7] == ["homeassistant", "python", "-I", "-c"]
    script = (Path(__file__).parent.parent / "scripts" / "ha_container_write.py").read_text(encoding="utf-8")
    assert cmd[7] == script and cmd[8:] == ["delete"]
    assert value == "42"
    assert sum(len(a) for a in cmd) < 30000  # Windows command line limit is 32767 characters



def test_a_local_helper_failure_does_not_blame_dora():
    shown = w.friendly(RuntimeError("robot script exit 1: empty value refused"))
    assert "Dora did not accept" not in shown and "helper" in shown


# --- vacuum only (owner request 2026-12-05): the editor must never build or send a mop or water setting ---

MOPPY = "20-1-13:00-0100000-1-1-0-2-1124143369"


def test_a_task_with_a_water_setting_is_refused_before_any_send(tmp_path):
    t = FakeTransport2("")
    with pytest.raises(w.WriteRefused, match="vacuum only"):
        w.apply_changes([MOPPY], [], EXISTING, t, snapshot_dir=tmp_path)
    assert t.sent == []


def test_a_replaced_task_with_a_water_setting_is_refused(tmp_path):
    t = FakeTransport2("")
    with pytest.raises(w.WriteRefused, match="vacuum only"):
        w.apply_changes([], [], EXISTING, t, snapshot_dir=tmp_path,
                        replace_tasks=["12-1-14:00-1000000-1-1-0-3-1124143370"])
    assert t.sent == []


def test_build_task_never_builds_a_water_setting():
    with pytest.raises(ValueError, match="vacuum only"):
        w.ds.build_task(20, "13:00", ["Mon"], [4], 1, water=2)
    assert w.ds.build_task(20, "13:00", ["Mon"], [4], 1).split("-")[7] == "0"


def test_clear_cleaning_order_saves_the_old_order_then_posts_an_empty_sequence(tmp_path):
    calls = []
    s = {"url": "http://x", "token": "t", "entity": "vacuum.dora_l40"}
    r = w.clear_cleaning_order(s, {"2": 1, "11": 2}, snapshot_dir=tmp_path, post=lambda p, b: calls.append((p, b)))
    assert r == {"cleared": True, "order": []}
    assert calls == [(w.SEQUENCE_SERVICE, {"entity_id": "vacuum.dora_l40", "cleaning_sequence": []})]
    saved = list(tmp_path.glob("order-*.json"))
    assert len(saved) == 1 and '"11": 2' in saved[0].read_text(encoding="utf-8")


def test_clear_cleaning_order_failure_is_refused_in_plain_words(tmp_path):
    def boom(p, b):
        raise OSError("down")
    with pytest.raises(w.WriteRefused) as e:
        w.clear_cleaning_order({"url": "http://x", "token": "t", "entity": "vacuum.d"}, {}, snapshot_dir=tmp_path, post=boom)
    assert "Nothing was changed" in str(e.value) and "OSError" in e.value.detail


def test_set_cleaning_sequence_posts_the_ids_in_order(tmp_path):
    calls = []
    s = {"url": "http://x", "token": "t", "entity": "vacuum.d"}
    r = w.set_cleaning_sequence(s, [3, 1, 2], {}, snapshot_dir=tmp_path, post=lambda p, b: calls.append((p, b)))
    assert r == {"cleared": False, "order": [3, 1, 2]}
    assert calls == [(w.SEQUENCE_SERVICE, {"entity_id": "vacuum.d", "cleaning_sequence": [3, 1, 2]})]


def test_action_mode_uses_one_batched_delete_when_the_transport_offers_it():
    class T:
        def __init__(self):
            self.calls = []

        def delete_many(self, ids):
            self.calls.append(("many", list(ids)))

        def delete(self, i):
            self.calls.append(("one", i))

        def send(self, value):
            self.calls.append(("send", value))

        def read(self):
            return "9-1-13:00-1111111-1-1-0-0-1"

    t = T()
    w.apply_changes(["9-1-13:00-1111111-1-1-0-0-1"], [5, 6], "5-1-13:00-1111111-1-1-0-0-1;6-1-13:00-1111111-1-1-0-0-1",
                     t, snapshot_dir=__import__("tempfile").mkdtemp(), delete_mode="action")
    assert t.calls[0] == ("many", [5, 6]) and t.calls[1][0] == "send"


def test_action_mode_uses_one_sync_call_when_the_transport_offers_it():
    one = "9-1-13:00-1111111-1-1-0-0-1"

    class T:
        def __init__(self):
            self.calls = []

        def sync(self, ids, value):
            self.calls.append(("sync", list(ids), value))
            return one

        def send(self, value):
            raise AssertionError("sync replaces send")

        def read(self):
            raise AssertionError("sync replaces read")

    t = T()
    r = w.apply_changes([one], [5], "5-1-13:00-1111111-1-1-0-0-1", t,
                        snapshot_dir=__import__("tempfile").mkdtemp(), delete_mode="action")
    assert t.calls == [("sync", [5], one)] and r["verified"] is True


# --- BL-171 stale-list guard, BL-172 honest partial failure ---

def _load_container_script():
    import importlib.util
    p = Path(__file__).parent.parent / "scripts" / "ha_container_write.py"
    spec = importlib.util.spec_from_file_location("ha_container_write_under_test", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_schedules_match_compares_by_id_ignoring_order_and_empty_parts():
    m = _load_container_script()
    a = "5-1-13:00-1111111-1-1-0-0-1;9-1-14:00-1000000-1-1-0-0-1"
    assert m.schedules_match(a, "9-1-14:00-1000000-1-1-0-0-1;;5-1-13:00-1111111-1-1-0-0-1;")
    assert not m.schedules_match(a, "5-1-13:00-1111111-1-1-0-0-1")
    assert not m.schedules_match(a, a.replace("13:00", "13:30"))
    assert m.schedules_match("", None)


def test_container_sync_result_refused_changed_raises_write_refused(monkeypatch):
    import json
    monkeypatch.setattr(w.ContainerTransport, "ENABLED", True)
    seen = {}

    def fake_run(self, mode, value=None):
        seen["job"] = value
        return '{"refused": "changed", "read": "1-1-x"}\n'
    monkeypatch.setattr(w.ContainerTransport, "_run", fake_run)
    with pytest.raises(w.WriteRefused, match="changed since you reviewed it"):
        w.ContainerTransport().sync([5], None, expect=EXISTING)
    assert json.loads(seen["job"])["expect"] == EXISTING


def test_sync_read_back_with_no_value_says_the_write_was_sent_not_that_nothing_was_written(monkeypatch, tmp_path):
    # scripts/ha_container_write.py sync prints this and exits 1 only AFTER set_property returned a truthy result,
    # so the write was accepted. The old path turned it into "nothing was written", which is false.
    monkeypatch.setattr(w.ContainerTransport, "ENABLED", True)

    class Done:
        returncode = 1
        stderr = ""
        stdout = ('read-back has no value for the schedule entry: counted as a mismatch\n'
                  '{"deleted": []}\n')
    monkeypatch.setattr(w.subprocess, "run", lambda cmd, **kw: Done())
    with pytest.raises(w.WriteRefused) as ex:
        w.apply_changes([NEW], [], EXISTING, w.ContainerTransport(), snapshot_dir=tmp_path, delete_mode="action")
    shown = str(ex.value)
    assert "nothing was written" not in shown.lower(), shown
    assert "was sent" in shown and "reload" in shown.lower(), shown
    for jargon in ("exit 1", "Traceback", "docker", "RuntimeError", "read-back has no value"):
        assert jargon not in shown
    assert "read-back has no value" in ex.value.detail


def _no_value_transport(monkeypatch, stdout, stderr=""):
    monkeypatch.setattr(w.ContainerTransport, "ENABLED", True)

    class Done:
        returncode = 1

    Done.stdout, Done.stderr = stdout, stderr
    monkeypatch.setattr(w.subprocess, "run", lambda cmd, **kw: Done())
    return w.ContainerTransport()


def test_no_value_marker_is_found_even_when_the_output_is_noisy(monkeypatch):
    # Audit defect: only the last 3 lines were kept, so noise after the marker hid it and the user was told nothing was written.
    noise = "\n".join(f"warning {i}" for i in range(6))
    stdout = ("read-back has no value for the schedule entry: counted as a mismatch\n"
              + noise + '\n{"deleted": []}\n')
    stderr = "stderr warning one\nstderr warning two\n"
    t = _no_value_transport(monkeypatch, stdout, stderr)
    with pytest.raises(w.WriteRefused) as ex:
        t.sync([], NEW)
    shown = str(ex.value)
    assert shown == w.ContainerTransport.UNVERIFIED_MSG, shown
    assert "nothing was written" not in shown.lower()


def test_delete_only_no_value_says_the_delete_was_sent_and_keeps_the_ids(monkeypatch):
    # A job with write null sends no schedule, so the message must not say the schedule was sent.
    stdout = ("delete 42 returned: {}\ndelete 43 returned: {}\n"
              "read-back has no value for the schedule entry: counted as a mismatch\n"
              '{"deleted": [42, 43]}\n')
    t = _no_value_transport(monkeypatch, stdout)
    with pytest.raises(w.WriteRefused) as ex:
        t.sync([42, 43], None)
    shown = str(ex.value)
    assert "schedule was sent" not in shown.lower(), shown
    assert "delete" in shown.lower() and "was sent" in shown, shown
    assert "42" in shown and "43" in shown, shown
    assert "reload" in shown.lower() and "nothing was written" not in shown.lower(), shown
    assert ex.value.sent is True


def test_stale_refusal_passes_through_untouched_and_nothing_is_recorded(tmp_path):
    class Stale(FakeTransport2):
        def sync(self, ids, value, expect=None):
            self.expect = expect
            return w.ContainerTransport._parse_sync('{"refused": "changed", "read": "x"}')
    t = Stale("")
    with pytest.raises(w.WriteRefused) as ex:
        w.apply_changes([NEW], [5], EXISTING, t, snapshot_dir=tmp_path, delete_mode="action")
    assert str(ex.value).startswith("Dora's schedule changed since you reviewed it. Nothing was deleted or written.")
    assert t.sent == [] and t.deleted == [] and t.expect == EXISTING


def test_expect_is_only_passed_to_a_sync_that_accepts_it(tmp_path):
    got = {}

    class New:
        def sync(self, ids, value, expect=None):
            got["expect"] = expect
            return EXISTING
    w.apply_changes([], [5], EXISTING, New(), snapshot_dir=tmp_path, delete_mode="action")
    assert got["expect"] == EXISTING


def test_partial_failure_after_deletes_does_not_claim_nothing_was_written(tmp_path):
    class Boom(FakeTransport2):
        def send(self, value):
            raise RuntimeError("cloud said no")
    with pytest.raises(w.WriteRefused) as ex:
        w.apply_changes([NEW], [5], EXISTING, Boom(""), snapshot_dir=tmp_path, delete_mode="action")
    shown = str(ex.value)
    assert "nothing was written" not in shown.lower()
    assert "may already be deleted" in shown and "5" in shown and "Reload" in shown
    raw5 = [s for s in EXISTING.split(";") if s.startswith("5-")][0]
    assert raw5 in ex.value.detail
