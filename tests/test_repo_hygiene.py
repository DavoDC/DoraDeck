"""BL-153 guard tests: the repo stays safe to publish."""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def tracked():
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, timeout=20).stdout
    return [p for p in out.splitlines() if p]


def test_secret_and_local_files_are_never_tracked():
    bad = [p for p in tracked() if p == "config/config.json" or p.startswith(("data/", "TEMP/"))
           or p.endswith((".key", ".pem", ".token")) or Path(p).name.startswith(".env")]
    assert bad == []


def test_gitignore_covers_secrets_and_local_state():
    text = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for needle in ("config/config.json", ".env", "*.key", "*.pem", "data/", "TEMP/"):
        assert needle in text


def test_example_config_has_only_placeholders():
    text = (ROOT / "config" / "config.example.json").read_text(encoding="utf-8")
    assert "YOUR_LONG_LIVED_TOKEN_HERE" in text
    assert not re.search(r"eyJ[A-Za-z0-9_-]{20,}", text)
    assert not re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", text.replace("127.0.0.1", ""))


def test_tracked_text_has_no_workspace_paths_or_long_tokens():
    skip = {Path(__file__).name}
    for p in tracked():
        f = ROOT / p
        if f.name in skip or f.suffix not in (".py", ".md", ".json", ".html", ".bat", ".txt"):
            continue
        text = f.read_text(encoding="utf-8", errors="ignore")
        assert "PRIVATE_NOTES" not in text, p
        assert not re.search(r"eyJ[A-Za-z0-9_-]{30,}", text), p


def test_requirements_file_lists_the_runtime_packages():
    text = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    for pkg in ("numpy", "pillow", "pystray", "pytest"):
        assert pkg in text
