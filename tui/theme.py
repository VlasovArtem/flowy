"""The board's colours (the canvas palette), its Textual theme and the CSS the screens share."""
from __future__ import annotations

from textual.theme import Theme

NARROW_COLS = 80  # below this many columns the board stacks its panes

RED, GREEN, YELLOW, BLUE, DIM = "#ff7b72", "#7ee787", "#e3b341", "#6cb6ff", "#8b93a1"

FLOWY_THEME = Theme(name="flowy", background="#0f1115", surface="#161a21", panel="#2a303b", foreground="#d6d9de",
                    primary=BLUE, success=GREEN, warning=YELLOW, error=RED, dark=True,
                    variables={"block-cursor-background": "#1f3a5f"})

SHARED_CSS = f"""
HeaderBar {{ height: auto; padding: 0 1; background: $surface; }}
HeaderBar > Horizontal {{ height: 1; }}
HeaderBar #crumbs {{ width: 1fr; text-wrap: nowrap; text-overflow: ellipsis; }}
HeaderBar #status {{ width: auto; max-width: 70%; padding-left: 2; text-align: right; text-wrap: nowrap; text-overflow: ellipsis;
    color: {DIM}; }}
HeaderBar #extra {{ height: auto; max-height: 9; }}
#info {{ height: auto; max-height: 8; padding: 0 1; }}
DataTable {{ width: 1fr; height: 1fr; }}
#panel {{ width: 40; padding: 0 1; border-left: solid $panel; }}
#detail {{ height: auto; max-height: 8; padding: 0 1; color: $text-muted; border-top: solid $panel; }}
.dialog {{ width: 100; max-width: 95%; height: auto; max-height: 90%; padding: 1 2; background: $surface;
    border: solid $primary; }}
/* max-height 1fr: the body fits its content, and scrolls in the rows the docked head and fixed part leave */
.dialog > .head {{ dock: top; height: auto; }}
.dialog > .body {{ height: auto; max-height: 1fr; }}
.dialog > .fixed {{ dock: bottom; height: auto; }}
.dialog .buttons {{ height: auto; align-horizontal: right; }}
/* here, not in the dialogs' DEFAULT_CSS: app CSS beats it whatever the selector */
CloseDialog > .dialog {{ border: solid $error; }}
/* the stage timeline of the Task (#timeline) and Feature (#stages) screens */
.timeline {{ height: auto; }}
.timeline > Static {{ width: auto; }}
.timeline > .step {{ padding: 0 1; border: round $panel; color: {DIM}; }}
.timeline > .step.-now {{ border: round {BLUE}; background: $block-cursor-background; color: $foreground;
    text-style: bold; }}
.timeline > .arrow {{ padding: 1 1 0 1; color: {DIM}; }}
/* a short or narrow terminal: the feature's steps in two columns, without borders */
#stages.-compact {{ layout: grid; grid-size: 2; grid-rows: 1; height: auto; padding: 0 1; }}
#stages.-compact > .step {{ border: none; }}
#stages.-compact > .arrow {{ display: none; }}
#detail.-flush {{ border-top: none; }}
#change.-flush {{ height: 1; border: none; text-wrap: nowrap; text-overflow: ellipsis; }}
/* narrow terminals (below NARROW_COLS): the Board app carries -narrow; panes stack, dialogs take the width */
.-narrow #panel {{ width: 1fr; height: 8; min-height: 3; border-left: none; border-top: solid $panel; }}
.-narrow .dialog {{ width: 100%; max-width: 100%; padding: 0 1; }}
.-narrow .dialog Button {{ min-width: 8; }}
.-narrow ConfirmDialog > VerticalScroll {{ width: 100%; max-width: 100%; padding: 0 1; }}
/* here, not in the screens' CSS: that is scoped under the screen, which sits below the app that has -narrow */
.-narrow #panes {{ layout: vertical; }}
.-narrow #main {{ width: 100%; height: 1fr; }}
.-narrow #inbox-list {{ width: 100%; height: 1fr; }}
.-narrow #inbox-right {{ width: 100%; height: 8; min-height: 3; border-left: none; border-top: solid $panel; }}
.-narrow InboxScreen.-answering #inbox-list {{ display: none; }}
.-narrow InboxScreen.-answering #inbox-right {{ height: 1fr; border-top: none; padding: 0; }}
.-narrow #boxes {{ layout: vertical; }}
.-narrow #facts {{ width: 100%; }}
.-narrow #files {{ width: 100%; margin-left: 0; }}
.-narrow #card {{ grid-size: 1; grid-columns: 1fr; grid-rows: auto; margin: 0; padding: 0; border: none; }}
.-narrow #legend {{ display: none; }}
.-narrow HeaderBar #status {{ max-width: 50%; }}
"""
