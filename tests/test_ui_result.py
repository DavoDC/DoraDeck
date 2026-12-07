"""The send result dialog: a read-back mismatch must show what differs and must keep the draft (UI-3)."""
from pathlib import Path

HTML = (Path(__file__).parent.parent / "src" / "editor_ui.html").read_text(encoding="utf-8")


def result_block():
    return HTML.split("if (m.result) {")[1].split("var pv = m.pv")[0]


def test_mismatch_lists_missing_unexpected_and_changed_tasks():
    block = result_block()
    for key in ("'missing'", "'unexpected'", "'changed'"):
        assert key in block, key


def test_draft_is_cleared_only_when_the_robot_confirmed():
    block = result_block()
    assert "if (res.ok && res.verified) S.draft" in block
    assert "if (res.ok) S.draft" not in block
