"""Port constants match the documented ports (WS-009 drift test)."""
from pathlib import Path

import doradeck_edit as de
import doradeck_web as web

README = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")


def test_default_ports_are_the_documented_ones():
    assert web.DEFAULT_PORT == 8477 and de.DEFAULT_PORT == 8478
    assert "port 8477" in README and "port 8478" in README
