"""A pre-send refusal keeps the plan id valid, so a retry after the fault is cleared needs no new review.

Part 1 drives the editor server with a failing snapshot write. Part 2 checks the two other snapshot writers
(apply_task, set_cleaning_sequence) refuse as WriteRefused with nothing sent. The transport is always faked.
"""
import json
from pathlib import Path

import pytest

import dreame_write as w
from test_doradeck_edit import DRAFT, ROBOT4, FakeTransport, call, reviewed, start
from test_snapshot_failure import EXISTING, NEW, _Recorder, _snapshot_write_fails


def test_snapshot_refusal_rearms_the_plan_id_for_a_retry(tmp_path, monkeypatch):
    t = FakeTransport(True)
    t.live = ROBOT4  # the robot read works: the refusal comes from the snapshot, not the read
    s = start(tmp_path, transport=t)
    try:
        tok, pid = reviewed(s)
        body = dict(DRAFT, confirm=True, plan_id=pid)
        _snapshot_write_fails(monkeypatch)
        status, _, out = call(s, "POST", "/api/apply", body, {"X-CSRF": tok})
        assert status != 200 and t.sent == [], f"the first apply must be refused with nothing sent: {status} {out}"
        monkeypatch.undo()
        status, _, out = call(s, "POST", "/api/apply", body, {"X-CSRF": tok})
        assert status == 200, f"the same plan id must still be valid after a pre-send refusal: {status} {out}"
        assert len(t.sent) == 1 and json.loads(out)["verified"] is True
    finally:
        s.shutdown()
        s.server_close()


def test_apply_task_snapshot_oserror_refuses_and_sends_nothing(tmp_path, monkeypatch):
    approval = tmp_path / "approved.txt"
    approval.write_text(NEW + "\n", encoding="utf-8")
    _snapshot_write_fails(monkeypatch)
    t = _Recorder()
    with pytest.raises(w.WriteRefused):
        w.apply_task(NEW, EXISTING, t, approval_file=approval, snapshot_dir=tmp_path)
    assert t.sends == [], f"nothing may reach the robot, got {t.sends}"


def test_set_cleaning_sequence_snapshot_oserror_refuses_and_sends_nothing(tmp_path, monkeypatch):
    real = Path.write_text

    def boom(self, *a, **k):  # set_cleaning_sequence saves its undo record as order-*.json, not snapshot-*.txt
        if self.name.startswith("order-"):
            raise OSError(28, "No space left on device")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "write_text", boom)
    posts = []
    settings = {"url": "http://127.0.0.1:1", "token": "test-token", "entity": "vacuum.dora_l40"}
    with pytest.raises(w.WriteRefused):
        w.set_cleaning_sequence(settings, [2, 1], {"2": 1}, snapshot_dir=tmp_path,
                                post=lambda path, body: posts.append((path, body)))
    assert posts == [], f"nothing may reach Home Assistant, got {posts}"
