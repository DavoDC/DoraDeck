"""The one web page is the editor, on its documented port (WS-009 drift test)."""
from pathlib import Path

import doradeck_edit as de

README = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")


def test_default_port_is_the_documented_one():
    assert de.DEFAULT_PORT == 8478
    assert "port 8478" in README and "8477" not in README
