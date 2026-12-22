"""Name guards for the editor page script: no top-level function is declared twice,
and roomName resolves a real name under node (the second declaration used to win silently)."""
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parent.parent / "src" / "editor_ui.html"
DECL = re.compile(r"^function\s+([A-Za-z_$][\w$]*)\s*\(", re.M)


def _script():
    ui = UI.read_text(encoding="utf-8")
    return max(re.findall(r"<script[^>]*>(.*?)</script>", ui, re.S), key=len)


def _top_functions(js):
    """Every column-0 function declaration, brace-matched to its closing brace."""
    blocks, lines, i = [], js.splitlines(), 0
    while i < len(lines):
        if DECL.match(lines[i]):
            depth, block = 0, []
            while i < len(lines):
                block.append(lines[i])
                depth += lines[i].count("{") - lines[i].count("}")
                i += 1
                if depth <= 0:
                    break
            blocks.append("\n".join(block))
        else:
            i += 1
    return blocks


def test_no_top_level_function_name_is_declared_twice():
    names = DECL.findall(_script())
    dupes = sorted(n for n, c in Counter(names).items() if c > 1)
    assert not dupes, "declared twice at top level (the last one silently wins): " + ", ".join(dupes)


def test_room_name_resolves_under_node(tmp_path):
    """Load every top-level function (last declaration wins, as in the page) and call roomName."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    stub = "var S = {data: {floor_names: {UpperMap: {'12': 'Kitchen'}}}, mapNames: {}, rooms: [], maps: [], floor: null};\n"
    prog = stub + "\n".join(_top_functions(_script())) + "\nprocess.stdout.write(String(roomName('12', 'Upper')));\n"
    f = tmp_path / "helpers.js"
    f.write_text(prog, encoding="utf-8")
    r = subprocess.run([node, str(f)], capture_output=True, text=True, timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert r.returncode == 0, r.stderr
    assert r.stdout == "Kitchen"
