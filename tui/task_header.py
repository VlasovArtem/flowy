"""The task header shared by the board's Task screen and the task page: one line wide, two lines narrow."""
from __future__ import annotations

import pathlib
import sys

from rich.text import Text
from textual.widget import Widget

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "bin"))
import flowy_task_view as tv  # noqa: E402

from theme import DIM, NARROW_COLS, RED  # noqa: E402

PARTS = (("stage", "stage"), ("step", "step"), ("attempt", "attempt"), ("pr", "PR"), ("need", "need"),
         ("cost", "cost"))


def header_fields(view) -> dict:
    """tv.header plus the progress text `n/m` (or `-`)."""
    fields = tv.header(view)
    p = tv.progress(view)
    fields["progress"] = f"{p[0]}/{p[1]}" if p else tv.PLACEHOLDER
    return fields


class TaskHeader(Widget):
    DEFAULT_CSS = "TaskHeader { height: auto; padding: 0 1; }"

    def __init__(self, fields: dict | None = None, **kw) -> None:
        super().__init__(**kw)
        self.fields = dict(fields or {})

    def update_fields(self, fields: dict) -> None:
        self.fields = dict(fields)
        self.refresh(layout=True)

    def on_resize(self) -> None:
        self.refresh(layout=True)

    def narrow(self) -> bool:
        try:
            return self.app.size.width < NARROW_COLS
        except Exception:  # noqa: BLE001 - no running app
            return False

    def _line(self, text: Text, keys) -> None:
        for key in keys:
            if text.plain:
                text.append(" · ", style=DIM)
            label = dict(PARTS)[key]
            text.append(f"{label} ", style=DIM)
            text.append(str(self.fields.get(key, "-")))

    def render(self) -> Text:
        out = []
        if self.narrow():
            first, second = Text(no_wrap=True, overflow="ellipsis"), Text(no_wrap=True, overflow="ellipsis")
            self._line(first, ("stage", "step", "need"))
            self._line(second, ("pr", "cost"))
            if self.fields.get("progress", "-") != "-":
                second.append(f" · {self.fields['progress']}", style=DIM)
            out = [first, second]
        else:
            line = Text(no_wrap=True, overflow="ellipsis")
            self._line(line, [k for k, _ in PARTS])
            if self.fields.get("progress", "-") != "-":
                line.append(f" · {self.fields['progress']}", style=DIM)
            out = [line]
        if self.fields.get("error"):
            out.append(Text(str(self.fields["error"]), style=RED + " dim", no_wrap=True, overflow="ellipsis"))
        return Text("\n").join(out)
