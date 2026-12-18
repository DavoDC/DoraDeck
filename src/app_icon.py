"""The one DoraDeck app icon. Tray, browser favicon, header mark and the .ico all derive from render().

A flat robot-vacuum top view (light disc, dark turret) on a dark rounded badge, drawn from a few
flat shapes so it holds up at 16 px (the detailed look is for 48 px and up only). The state is only a
small coloured dot in the bottom-right corner, never a different glyph.
Pillow is needed to RENDER (tray, scripts/build_icons.py); the servers read the pre-rendered assets.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ICONS_DIR = ROOT / "assets" / "icons"
ICO_PATH = ROOT / "assets" / "DoraDeck.ico"
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
STATE_PNG_SIZE = 64

INK = "#20262B"
PAPER = "#EEF0EC"
SIGNAL = "#F2C230"
STATES = {"OK": "#3DBB7A", "ACTIVE": "#F2C230", "ISSUE": "#E5484D", "OFFLINE": "#8A93A0"}


def verdict(payload):
    """One health verdict for every surface, from a /api/state payload (None = not answering)."""
    if not payload or not payload.get("ok") or payload.get("offline"):
        return "OFFLINE"
    state = str((payload.get("robot") or {}).get("state", "")).lower()
    if state == "error":
        return "ISSUE"
    if state in ("cleaning", "returning", "segment_cleaning", "zone_cleaning", "spot_cleaning"):
        return "ACTIVE"
    return "OK"


def render(state=None, size=64, bare=False):
    """The app icon at size px. state None = plain icon (.ico, header); a state adds only the corner dot."""
    from PIL import Image, ImageDraw
    big = max(size * 4, 256)
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    def circle(cx, cy, r, fill):
        d.ellipse((big * (cx - r), big * (cy - r), big * (cx + r), big * (cy + r)), fill=fill)

    if bare:  # tray: no badge, the disc fills the slot, a thin dark rim keeps it visible on light taskbars
        circle(0.5, 0.5, 0.5, INK)
        circle(0.5, 0.5, 0.45, PAPER)
        circle(0.5, 0.40, 0.16, INK)
        circle(0.5, 0.40, 0.065, SIGNAL)
    else:
        d.rounded_rectangle((0, 0, big - 1, big - 1), radius=big * 0.19, fill=INK)
        circle(0.5, 0.5, 0.34, PAPER)
        circle(0.5, 0.40, 0.115, INK)
        circle(0.5, 0.40, 0.045, SIGNAL)
    if state is not None:
        r, c = (0.25, 0.74) if bare else (0.215, 0.76)
        circle(c, c, r, INK)
        circle(c, c, r - 0.05, STATES[state])
    return img.resize((size, size), Image.LANCZOS)


def build_all(icons_dir=ICONS_DIR, ico_path=ICO_PATH):
    """Regenerate every derived file from render(). Returns the written paths."""
    icons_dir, ico_path = Path(icons_dir), Path(ico_path)
    icons_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name in ["app"] + [s.lower() for s in STATES]:
        state = None if name == "app" else name.upper()
        p = icons_dir / f"{name}.png"
        render(state, STATE_PNG_SIZE).save(p, optimize=True)
        written.append(p)
    for sz in TOUCH_SIZES:
        p = icons_dir / f"touch-{sz}.png"
        render_touch(sz).save(p, optimize=True)
        written.append(p)
    render(None, 256).save(ico_path, sizes=[(s, s) for s in ICO_SIZES])
    written.append(ico_path)
    return written


TOUCH_SIZES = (180, 192, 512)  # apple-touch-icon and the two manifest sizes a phone asks for
MANIFEST = {"name": "DoraDeck", "short_name": "DoraDeck", "start_url": "/", "scope": "/", "display": "standalone",
            "background_color": "#12171B", "theme_color": "#12171B",
            "icons": [{"src": f"/icon-{s}.png", "sizes": f"{s}x{s}", "type": "image/png", "purpose": "any"} for s in (192, 512)]}


def render_touch(size):
    """Home-screen PNG: the badge art on an opaque INK tile (iOS rounds it; transparent corners turn black)."""
    from PIL import Image
    art = render(None, size)
    tile = Image.new("RGB", (size, size), INK)
    tile.paste(art, (0, 0), art)
    return tile


def ico_bytes(path=ICO_PATH):
    return Path(path).read_bytes()


def png_bytes(name="app", icons_dir=ICONS_DIR):
    return (Path(icons_dir) / f"{name}.png").read_bytes()
