"""The fonts of the windows: each system's own. Asking for one it does not have costs time."""

from __future__ import annotations

import sys

ON_A_MAC = sys.platform == "darwin"
UI_FONT = ".AppleSystemUIFont" if ON_A_MAC else "Segoe UI"
FIXED_FONT = "Menlo" if ON_A_MAC else "Consolas"


def with_fonts(style: str) -> str:
    """A style sheet with its `@ui-font` and `@fixed-font` written out."""
    return style.replace("@ui-font", f"'{UI_FONT}', sans-serif").replace("@fixed-font", f"'{FIXED_FONT}', monospace")
