"""The task header shared by the board's Task screen and the task page: one line wide, two lines narrow."""
from __future__ import annotations

import pathlib
import sys

from rich.cells import cell_len
from rich.text import Text
from textual.widget import Widget

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "bin"))
import flowy_task_view as tv  # noqa: E402

from theme import BLUE, DIM, GREEN, NARROW_COLS, RED, YELLOW  # noqa: E402

PARTS = (("stage", "stage"), ("step", "step"), ("attempt", "attempt"), ("pr", "PR"), ("need", "need"),
         ("cost", "cost"))


def header_fields(view) -> dict:
    """tv.header plus the progress text `n/m` and the elapsed time (or `-`)."""
    fields = tv.header(view)
    p = tv.progress(view)
    fields["progress"] = f"{p[0]}/{p[1]}" if p else tv.PLACEHOLDER
    fields["elapsed"] = tv.elapsed(view)
    fields["status"] = tv.task_status(view)[0]
    fields["colour"] = tv.colour(view)
    return fields


DETAILS = (("attempts", "attempt"), ("issue", "issue"), ("branch", "branch"), ("base", "base"),
           ("review", "review"))


def review_level(task_dir) -> str:
    """`review:` of tasks/<n>/0_plan.md front matter, `-` when absent."""
    try:
        text = (pathlib.Path(task_dir) / "0_plan.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "-"
    if text.startswith("---"):
        for line in text.split("---", 2)[1].splitlines():
            if line.startswith("review:"):
                return line.split(":", 1)[1].strip() or "-"
    return "-"


def details(task_dir, task: dict) -> dict:
    """The detail values shared by the board's task screen and the page: review level and attempts."""
    attempt = task.get("attempt")
    return {"review": review_level(task_dir), "attempts": "-" if attempt in (None, "") else str(attempt)}


def detail_fields(view) -> dict:
    """The details block of the page (AC-35, AC-36): attempt `n of m`, issue, branch, base, review level."""
    task = view.task
    if not task:
        return {}
    return {"attempts": tv.attempts_text(view),
            "issue": f"#{task['issue']}" if task.get("issue") not in (None, "") else tv.PLACEHOLDER,
            "branch": tv._text(task.get("branch")), "base": tv._text(task.get("base")),
            "review": review_level(view.task_dir)}


class TaskDetails(Widget):
    """The detail values shared with the board's task screen, wrapped over as many lines as the width needs."""
    DEFAULT_CSS = "TaskDetails { height: auto; padding: 0 1; }"

    def __init__(self, fields: dict | None = None, **kw) -> None:
        super().__init__(**kw)
        self.fields = dict(fields or {})

    def update_fields(self, fields: dict) -> None:
        self.fields = dict(fields)
        self.refresh(layout=True)

    def render(self) -> Text:
        text = Text(overflow="fold")
        for key, label in DETAILS:
            if text.plain:
                text.append(" · ", style=DIM)
            text.append(f"{label} ", style=DIM)
            text.append(str(self.fields.get(key, "-")))
        return text

    def get_content_height(self, container, viewport, width) -> int:
        return max(1, len(self.render().wrap(self.app.console, max(width, 1))))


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

    def _width(self) -> int:
        width = self.size.width  # the content width: Textual excludes the padding
        if not width:
            try:
                width = self.app.size.width - 2  # the padding
            except Exception:  # noqa: BLE001 - no running app
                width = 78
        return max(20, width)

    def _base(self) -> str:
        return {"red": RED, "green": GREEN, "blue": BLUE, "yellow": YELLOW}.get(str(self.fields.get("colour", "default")), "")

    def _fits(self, keys, width, extra="") -> bool:
        """True when the line keeps every field whole once the need is cut to its shortest form."""
        need = " ".join(str(self.fields.get("need", "-")).split()) or "-"
        if "need" in keys and len(need) > 9:
            need = need[:8] + "…"
        total = 0
        for key in keys:
            value = need if key == "need" else str(self.fields.get(key, "-"))
            total += cell_len(f"{dict(PARTS)[key]} {value}")
        total += 3 * (len(keys) - 1) + (3 + cell_len(extra) if extra else 0)
        return total <= width

    def _line(self, keys, width, extra="") -> Text:
        """One line that fits `width`: a long need is cut (with an ellipsis), the fields after it stay."""
        need = " ".join(str(self.fields.get("need", "-")).split()) or "-"

        tail = f" · {extra}" if extra else ""
        base = self._base()

        def build(need_text):
            text = Text(no_wrap=True, overflow="ellipsis")
            for key in keys:
                if text.plain:
                    text.append(" · ", style=DIM)
                text.append(f"{dict(PARTS)[key]} ", style=DIM)
                text.append(need_text if key == "need" else str(self.fields.get(key, "-")), style=base)
            return text

        text = build(need)
        over = text.cell_len + len(tail) - width
        if "need" in keys and over > 0:
            keep = max(len(need) - over - 1, 8)
            text = build(need[:keep] + "…" if keep < len(need) else need)
        if text.cell_len + len(tail) > width:  # the progress and elapsed time stay, the fields before them are cut
            text.truncate(max(width - len(tail), 1), overflow="ellipsis")
        if tail:
            text.append(tail, style=DIM)
        text.truncate(width, overflow="ellipsis")
        return text

    def render(self) -> Text:
        width = self._width()
        progress = self.fields.get("progress", "-")
        extra = [str(v) for v in (progress, self.fields.get("elapsed", "-")) if v not in ("-", "", None)]
        progress = " · ".join(extra)
        cost_line = None
        if self.narrow():
            second = ["pr", "attempt", "cost"]
            if not self._fits(second, width, progress):
                second.remove("cost")
                cost_line = True
            out = [self._line(("stage", "step", "need"), width), self._line(second, width, progress)]
        else:
            keys = [k for k, _ in PARTS]
            if not self._fits(keys, width, progress):
                keys.remove("cost")
                cost_line = True
            out = [self._line(keys, width, progress)]
        if cost_line:
            line = Text(overflow="fold")  # wraps, never loses tokens
            line.append("cost ", style=DIM)
            line.append(str(self.fields.get("cost", "-")), style=self._base())
            out.append(line)
        if self.fields.get("error"):
            err = Text(" ".join(str(self.fields["error"]).split()), style=RED + " dim", no_wrap=True,
                       overflow="ellipsis")
            err.truncate(width, overflow="ellipsis")
            out.append(err)
        return Text("\n", overflow="ellipsis").join(out)
