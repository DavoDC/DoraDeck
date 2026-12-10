"""A corrupt config.json must end in one plain line naming the file, never a raw traceback."""
import pytest

import dreame_sched as d


def test_corrupt_config_exits_with_one_plain_line(tmp_path, monkeypatch):
    bad = tmp_path / "config.json"
    bad.write_text("{this is not json", encoding="utf-8")
    monkeypatch.setattr(d, "CONFIG_PATH", bad)
    for k in ("DORA_HA_URL", "DORA_HA_TOKEN", "DORA_HA_ENTITY"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(SystemExit) as exc:
        d.load_settings(bad)
    msg = str(exc.value.code)
    assert "\n" not in msg
    assert "config.json" in msg
    assert "config.example.json" in msg
    assert "delete" in msg
