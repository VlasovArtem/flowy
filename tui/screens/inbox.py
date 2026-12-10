"""The Inbox of a workspace: its plan reviews, questions and failed tasks."""
from __future__ import annotations

import json
import pathlib
import re
from datetime import datetime

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Footer, Static

import agterm
from board_links import esc
from board_model import LABEL, inbox_items
from theme import BLUE, RED, YELLOW

from .answer import AnswerDialog, record_answer
from .base import (BoardScreen, GroupedTable, HeaderBar, group_heading, orchestrator_session, rich_text,
                   session_cell)
from .feature import FeatureScreen

GROUPS = {"plan-review": ("▣", "PLAN REVIEWS", BLUE), "question": ("?", "QUESTIONS", YELLOW),
          "failed": ("✕", "FAILED TASKS", RED)}


def _age(since: str) -> str:
    try:
        then = datetime.fromisoformat(since.replace("Z", "+00:00"))
    except ValueError:
        return "-"
    seconds = max(0, int((datetime.now(then.tzinfo) - then).total_seconds()))
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def _asker(item: dict) -> str | None:
    """The session of the item: who asked the need, or who ran the failed task.

    A need without `to` was asked by its task's session, else by the feature orchestrator."""
    st, need = item["st"], item["need"]
    if need is None:
        return st["tasks"][item["task"]].get("session")
    if need.get("to"):
        return str(need["to"]).split(":")[0] or None
    task = (st.get("tasks") or {}).get(str(item["task"])) or {}
    return task.get("session") or orchestrator_session(st)


class InboxScreen(BoardScreen):
    COLUMNS = ("Item", "Feature", "Task", "Age", "Status")
    TITLE_COLUMN = 0
    BINDINGS = [
        Binding("enter", "open", "Open", show=False),
        Binding("j", "jump", "Jump to session"),
        Binding("escape", "app.pop_screen", "Back"),
        Binding("g", "app.refresh", "Refresh", show=False),
        Binding("q", "app.quit", "Quit", show=False),
    ]

    def __init__(self, ws: str) -> None:
        super().__init__()
        self.ws = ws
        self.items: dict[str, dict] = {}
        self._reviewing = False

    def compose(self) -> ComposeResult:
        yield HeaderBar()
        with Horizontal():
            yield GroupedTable("Answer / open review")
            with VerticalScroll(id="panel"):
                yield Static("", id="side")
        yield Footer()

    def refresh_data(self) -> None:
        items = inbox_items([st for st in self.app.features if st["_ws"] == self.ws])
        oldest = min((i["since"] for i in items if i["since"]), default="")
        self.query_one(HeaderBar).show(self.ws, "Inbox", counts=Text(f"{len(items)} items · oldest {_age(oldest)}"))
        rows, self.items = [], {}
        for kind, (glyph, title, color) in GROUPS.items():
            group = [i for i in items if i["kind"] == kind]
            if group:
                heading = group_heading(glyph, title, len(group), color)
                rows.append((f"g:{kind}", [heading] + [""] * (len(self.COLUMNS) - 1)))
            for item in group:
                need = item["need"]
                key = f"n:{item['feature']}:{need['id']}" if need else f"t:{item['feature']}:{item['task']}"
                self.items[key] = item
                rows.append((key, self.item_row(item)))
        self.fill(rows, next(iter(self.items), None))

    def item_row(self, item: dict) -> list[str]:
        need, status = item["need"], item["marker"]
        if need:
            text = need.get("text") or need["id"]
            if item["kind"] == "plan-review" and item["answerable"] and not agterm.has_agterm(self.ws):
                status = "needs agterm"
        else:
            task = item["st"]["tasks"][item["task"]]
            text = task.get("title") or "-"
            status = LABEL[task["stage"]]
        return [esc(text), esc(item["feature"]), esc(item["task"] or "-"), _age(item["since"]), esc(status)]

    def current(self) -> dict | None:
        return self.items.get(self.current_key())

    def update_panel(self) -> None:
        side = self.query_one("#side", Static)
        item = self.current()
        if item is None:
            side.update(Text("nothing waits on you"))
            return
        need = item["need"]
        task = f" · task {esc(item['task'])}" if item["task"] else ""
        lines = [f"[b]{esc(item['feature'])}[/]{task} · {session_cell(self.app, _asker(item))}", ""]
        if need:
            lines.append(esc(need.get("text") or ""))
            lines += [f"○ {esc(o)}" for o in need.get("options") or []]
        else:
            lines.append(esc(item["st"]["tasks"][item["task"]].get("note") or ""))
        if item["marker"]:
            lines.append(esc(item["marker"]))
        side.update(rich_text("\n".join(lines)))

    # ---------- actions ----------
    def action_open(self) -> None:
        item = self.current()
        if item is None:
            return
        st, need = item["st"], item["need"]
        if need is None:
            self.app.push_screen(FeatureScreen(st, item["task"]))
        elif not item["answerable"]:
            self.warn("answer in session", "information")
        elif item["kind"] == "question":
            self.app.push_screen(AnswerDialog(st, need),
                                 lambda text: text and self._answer(st, need, text))
        elif not agterm.has_agterm(self.ws):
            self.warn("needs agterm")
        elif self._reviewing:
            self.warn("a plan review is already open")
        else:
            self._reviewing = True
            self._review(st, need)

    def action_jump(self) -> None:
        item = self.current()
        if item is None:
            return
        sid = _asker(item)
        if not agterm.has_agterm(self.ws):
            self.warn("needs agterm")
        elif not sid or not agterm.is_live(self.app.live.get(sid.upper())):
            self.warn("no live session")
        elif not agterm.jump(sid, self.app.live):
            self.warn(f"could not select session {sid[:8]}", "error")

    # ---------- workers ----------
    def _say(self, message: str, severity: str = "information") -> None:
        self.app.call_from_thread(self.warn, message, severity)

    @work(thread=True)
    def _answer(self, st: dict, need: dict, text: str) -> None:
        stored, error = record_answer(st, need["id"], text)
        if stored is None:
            self._say(f"answer not recorded: {error}", "error")
            return
        self._send(st, need, f"ANSWER {need['id']}: {stored}", "answer", need["id"])

    def _send(self, st: dict, need: dict, message: str, kind: str, ref: str) -> None:
        """Deliver a recorded message (on a worker thread) and reload."""
        live, complete = agterm.live_snapshot()
        if agterm.deliver(st, message, need_id=need["id"], to=need["to"], brief_kind=kind, brief_ref=ref,
                          live=live, complete=complete):
            self._say(f"{st['feature']}: {need['id']} sent")
        else:
            self._say(f"{st['feature']}: {need['id']} recorded but not delivered", "error")
        self.app.call_from_thread(self.app.action_refresh)

    @work(thread=True)
    def _review(self, st: dict, need: dict) -> None:
        try:
            k = self._save_review(st)
            if k is None:
                return
            stored, error = record_answer(st, need["id"], f"reviewed reviews/plan-{k}.json")
            if stored is None:
                self._say(f"review not recorded: {error}", "error")
                return
            self._send(st, need, f"REVIEW approve-plan reviews/plan-{k}.json", "review", str(k))
        except (OSError, ValueError) as e:
            self._say(f"plan review failed: {e}", "error")
        finally:
            self._reviewing = False

    def _save_review(self, st: dict) -> int | None:
        """Review the plan and the ADR drafts, one page each, and save reviews/plan-<k>.json: k, or None."""
        fdir = pathlib.Path(st["_dir"])
        plan = fdir / "1_plan.md"
        if not plan.exists():
            self._say("1_plan.md not written yet", "warning")
            return None
        files = []
        for path in (plan, *sorted(fdir.glob("adr/*.md"))):
            name = path.relative_to(fdir).as_posix()
            rc, out = agterm.webrev(path, f"{st['feature']}: {name}")
            if rc == 2:  # dismissed: nothing is written or sent
                return None
            if rc != 0:
                self._say(f"plan review: {out.strip()[-300:] or f'exit {rc}'}", "error")
                return None
            files.append({"file": name, "annotations": out})
        taken = (re.fullmatch(r"plan-([0-9]+)\.json", p.name) for p in fdir.glob("reviews/plan-*.json"))
        k = 1 + max((int(m.group(1)) for m in taken if m), default=0)
        review = {"files": files, "submitted": datetime.now().isoformat(timespec="seconds")}
        agterm.write_private(str(fdir / "reviews" / f"plan-{k}.json"), json.dumps(review, indent=2) + "\n")
        return k
