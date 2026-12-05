"""One source icon drives every surface; the shipped assets must equal what render() produces."""
import io

import pytest

pytest.importorskip("PIL")
from PIL import Image  # noqa: E402

import app_icon as ai  # noqa: E402


def test_render_sizes_and_transparent_corner():
    for size in (16, 32, 64):
        img = ai.render(None, size)
        assert img.size == (size, size)
        assert img.getpixel((0, 0))[3] < 32  # rounded badge corner is (nearly) transparent
        assert img.getpixel((size // 2, size // 2))[3] == 255


def test_state_adds_only_a_corner_dot():
    plain, ok = ai.render(None, 64), ai.render("OK", 64)
    assert plain.getpixel((32, 32)) == ok.getpixel((32, 32))   # same artwork in the middle
    assert plain.getpixel((50, 50)) != ok.getpixel((50, 50))   # the dot is bottom-right
    assert ai.render("ISSUE", 64).getpixel((50, 50)) != ok.getpixel((50, 50))


def test_verdict_from_payload():
    assert ai.verdict(None) == "OFFLINE"
    assert ai.verdict({"ok": True, "offline": True, "robot": {}}) == "OFFLINE"
    assert ai.verdict({"ok": True, "offline": False, "robot": {"state": "error"}}) == "ISSUE"
    assert ai.verdict({"ok": True, "offline": False, "robot": {"state": "cleaning"}}) == "ACTIVE"
    assert ai.verdict({"ok": True, "offline": False, "robot": {"state": "docked"}}) == "OK"


def test_ico_has_the_standard_sizes():
    ico = Image.open(io.BytesIO(ai.ico_bytes()))
    assert {(s, s) for s in (16, 32, 48, 256)} <= set(ico.info["sizes"])


def test_shipped_assets_match_the_source(tmp_path):
    written = ai.build_all(tmp_path / "icons", tmp_path / "x.ico")
    for p in written:
        if p.suffix == ".png":
            assert p.read_bytes() == (ai.ICONS_DIR / p.name).read_bytes(), f"{p.name} is stale: run scripts/build_icons.py"
    assert (tmp_path / "x.ico").read_bytes() == ai.ico_bytes(), "ico is stale: run scripts/build_icons.py"
