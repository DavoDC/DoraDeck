"""Guard: every tracked .bat file uses CRLF line endings and .gitattributes pins them."""
import pathlib
import re
import subprocess

REPO = pathlib.Path(__file__).resolve().parent.parent
BARE_LF = re.compile(rb"(?<!\r)\n")


def _tracked_bat_files():
    result = subprocess.run(
        ["git", "ls-files", "*.bat"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return [REPO / line for line in result.stdout.splitlines() if line.strip()]


def test_tracked_bat_files_have_no_bare_lf():
    bat_files = _tracked_bat_files()
    assert bat_files, "expected at least one tracked .bat file"
    offenders = [
        str(path.relative_to(REPO))
        for path in bat_files
        if BARE_LF.search(path.read_bytes())
    ]
    assert not offenders, f"bat files with bare LF line endings: {offenders}"


def test_gitattributes_pins_bat_to_crlf():
    attributes = REPO / ".gitattributes"
    assert attributes.exists(), ".gitattributes is missing"
    rules = [line.strip() for line in attributes.read_text(encoding="utf-8").splitlines()]
    assert "*.bat text eol=crlf" in rules, f"rule missing from .gitattributes: {rules}"
