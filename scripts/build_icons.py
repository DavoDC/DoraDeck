"""Regenerate assets/icons/*.png and assets/DoraDeck.ico from src/app_icon.py (needs Pillow)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import app_icon  # noqa: E402

for p in app_icon.build_all():
    print("wrote", p)
