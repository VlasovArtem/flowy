"""The board's colours (the canvas palette), its Textual theme and the CSS the screens share."""
from __future__ import annotations

from textual.theme import Theme

RED, GREEN, YELLOW, BLUE, DIM = "#ff7b72", "#7ee787", "#e3b341", "#6cb6ff", "#8b93a1"

FLOWY_THEME = Theme(name="flowy", background="#0f1115", surface="#161a21", panel="#2a303b", foreground="#d6d9de",
                    primary=BLUE, success=GREEN, warning=YELLOW, error=RED, dark=True,
                    variables={"block-cursor-background": "#1f3a5f"})

SHARED_CSS = f"""
HeaderBar {{ height: auto; padding: 0 1; background: $surface; }}
HeaderBar > Horizontal {{ height: 1; }}
HeaderBar #crumbs {{ width: auto; }}
HeaderBar #status {{ width: 1fr; padding-left: 2; text-align: right; text-wrap: nowrap; text-overflow: ellipsis;
    color: {DIM}; }}
HeaderBar #extra {{ height: auto; max-height: 9; }}
#info {{ height: auto; max-height: 8; padding: 0 1; }}
DataTable {{ width: 1fr; height: 1fr; }}
#panel {{ width: 40; padding: 0 1; border-left: solid $panel; }}
#detail {{ height: auto; max-height: 8; padding: 0 1; color: $text-muted; border-top: solid $panel; }}
.dialog {{ width: 100; max-width: 95%; height: auto; max-height: 90%; padding: 1 2; background: $surface;
    border: solid $primary; }}
.dialog > .body {{ height: auto; }}
.dialog > .fixed {{ dock: bottom; height: auto; }}
.dialog .buttons {{ height: auto; align-horizontal: right; }}
"""
