"""The Inbox of a workspace: its plan reviews, questions and failed tasks."""
from __future__ import annotations

import json
import pathlib
import re
from datetime import datetime

from rich.cells import cell_len
from rich.text import Text
from textual import events, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import DataTable, Static

import agterm
import answers
import flowy_task_view as tv
import flowy_waiters
from board_links import esc
from board_model import LABEL, asker, inbox_items
from theme import BLUE, RED, YELLOW

from .answer import AnswerForm, record_answer
from .base import (BoardScreen, GroupedTable, HeaderBar, group_heading, rich_text, session_cell)
from .feature import FeatureScreen
from .footer import BoardFooter

GROUPS = {"plan-review": ("▣", "PLAN REVIEWS", BLUE), "question": ("?", "QUESTIONS", YELLOW),
          "failed": ("✕", "FAILED TASKS", RED)}
ITEM_WIDTH = 48  # the 52-cell list less the cell padding and the scrollbar
TEXT_ROOM = 16  # cells of the question a long delivery error leaves visible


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


def _answerable(item) -> bool:
    """A board need without `to` (a foreign feature's, or one whose machine values are not here) is only recorded."""
    need = item.get("need")
    if item["answerable"]:
        return True
    return bool(need) and need.get("reply") == "board" and not need.get("to") and not need.get("poll") \
        and not need.get("answer")


def _recorded_answer(need) -> bool:
    """An answer that was only recorded (a polled need, or a board need without `to`): nothing is delivered."""
    return bool(need) and bool(need.get("answer")) and bool(
        need.get("poll") or (need.get("reply") == "board" and not need.get("to")))


def _needs_agterm(item) -> bool:
    """Whether opening a plan review needs agterm: a board need without `to` is only recorded, so it does not."""
    need = item.get("need") or {}
    return item["kind"] == "plan-review" and bool(need.get("to") or need.get("poll"))


def _cut(text: str, width: int) -> str:
    """text on one line, shortened to width cells."""
    line = Text(" ".join(text.split()))
    line.truncate(max(width, 1), overflow="ellipsis")
    return line.plain


class InboxScreen(BoardScreen):
    COLUMNS = ("Item",)
    DEFAULT_CSS = """
    InboxScreen #inbox-list { width: 52; }
    InboxScreen #inbox-right { width: 1fr; padding: 0 1; border-left: solid $panel; }
    """
    BINDINGS = [
        Binding("enter", "open", "Open", show=False),
        Binding("tab", "tab(1)", "Next", show=False),
        Binding("shift+tab", "tab(-1)", "Previous", show=False),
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
        self._form: AnswerForm | None = None
        self._form_key: tuple | None = None
        self._sending: set[tuple[str, str]] = set()  # (feature, need id): here, so a rebuilt form cannot resend

    def compose(self) -> ComposeResult:
        yield HeaderBar()
        with Horizontal(id="panes"):
            with Vertical(id="inbox-list"):
                table = GroupedTable("Answer / open review")
                table.show_header = False
                yield table
            with Vertical(id="inbox-right"):
                with VerticalScroll(id="inbox-info"):
                    yield Static("", id="side")
        yield BoardFooter()

    def refresh_data(self) -> None:
        items = inbox_items([st for st in self.app.features if st["_ws"] == self.ws],
                            self.app.live, self.app.live_complete)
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
        self.fill(rows, next(iter(self.items), None), height=2)

    def item_width(self) -> int:
        """The cells a list line has: the table's width less the cell padding and the scrollbar (ITEM_WIDTH at 52)."""
        t = self.query_one(GroupedTable)
        if not t.size.width:
            return ITEM_WIDTH
        return max(t.size.width - 2 * t.cell_padding - t.styles.scrollbar_size_vertical, TEXT_ROOM)

    def item_row(self, item: dict) -> list[str]:
        """Two lines no wider than the list: where it is and its id, then its text, age and marker.

        A delivery error is shortened to fit; the panel has the id and the error in full."""
        need, room = item["need"], self.item_width()
        where = item["feature"] + (f" #{item['task']}" if item["task"] else "")
        if need:
            name, text, marker = need["id"], need.get("text") or need["id"], item["marker"]
            if _needs_agterm(item) and _answerable(item) and not agterm.has_agterm(self.ws):
                marker = "needs agterm"
        else:
            task = item["st"]["tasks"][item["task"]]
            name, text, marker = task.get("title") or "-", task.get("note") or "", LABEL[task["stage"]]
        if need:  # a long id is cut too, but the feature keeps some of its name
            where = _cut(where, max(room - cell_len(f" · {name}"), TEXT_ROOM))
        first = _cut(f"{where} · {name}", room)
        age, text, marker = _age(item["since"]), " ".join(text.split()), " ".join((marker or "").split())
        if marker.startswith("not delivered"):
            kept = min(cell_len(text), TEXT_ROOM) + cell_len(" · ") if text else 0
            marker = _cut(marker, room - cell_len(f"{age} · ") - kept)
        tail = " · ".join(filter(None, (age, marker)))
        second = f"{_cut(text, room - cell_len(f' · {tail}'))} · {tail}" if text else tail
        return [esc(first) + "\n" + esc(_cut(second, room))]

    def current(self) -> dict | None:
        return self.items.get(self.current_key())

    def head(self, item: dict) -> str:
        task = f" · task {esc(item['task'])}" if item["task"] else ""
        need = f" · {esc(item['need']['id'])}" if item["need"] else ""
        return f"[b]{esc(item['feature'])}[/]{task}{need} · {session_cell(self.app, asker(item))}"

    def update_panel(self) -> None:
        item = self.current()
        need = item["need"] if item else None
        asked = bool(need) and item["kind"] == "question" and _answerable(item)
        key = (item["feature"], need["id"], need.get("since")) if asked else None
        if key != self._form_key:
            self._drop_form()
        self.query_one("#inbox-info").display = key is None
        if key is None:
            self.query_one("#side", Static).update(self.info(item))
            return
        head = rich_text("\n".join([self.head(item), *([esc(item["marker"])] if item["marker"] else []), ""]))
        if self._form is None:
            self._form = AnswerForm(item["st"], need, head, sending=(item["feature"], need["id"]) in self._sending)
            self._form_key = key
            self.query_one("#inbox-right").mount(self._form)
        else:
            self._form.refresh_need(item["st"], need, head)

    def _drop_form(self) -> None:
        form, self._form, self._form_key = self._form, None, None
        self.remove_class("-answering")
        if form is None:
            return
        # what is typed next must not land in another need's form
        if self.focused is not None and form in self.focused.ancestors_with_self:
            self.query_one(DataTable).focus()
        form.display = False
        form.remove()

    def info(self, item: dict | None) -> Text:
        """The panel of an item that has no answer form."""
        if item is None:
            return Text("nothing waits on you")
        need = item["need"]
        lines = [self.head(item), ""]
        if need:
            lines.append(esc(need.get("text") or ""))
            visual = need.get("kind") == "visual-ok"
            lines += [f"○ {esc(o)}" for o in (tv.VISUAL_ANSWERS if visual else need.get("options") or [])]
            if visual:
                lines += [esc(x) for x in tv.visual_lines(self._task_dir(item["st"], need))]
            if _recorded_answer(need):
                lines += ["", f"answered: {esc(need['answer'])}"]
            elif not _answerable(item):
                lines += ["", "answer in session"]
            elif item["kind"] == "plan-review":
                lines += ["", "⏎ opens the review"]
        else:
            lines.append(esc(item["st"]["tasks"][item["task"]].get("note") or ""))
        if item["marker"]:
            lines.append(esc(item["marker"]))
        return rich_text("\n".join(lines))

    # ---------- actions ----------
    def _task_dir(self, st: dict, need: dict) -> pathlib.Path:
        return pathlib.Path(st["_dir"]) / "tasks" / str(need.get("task"))

    @work(thread=True)
    def _show_images(self, st: dict, need: dict) -> None:
        if not agterm.show_visual(self.ws, tv.visual_images(self._task_dir(st, need))):
            self._say("agterm refused the overlay", "error")

    def action_open(self, images: bool = True) -> None:
        item = self.current()
        if item is None:
            return
        st, need = item["st"], item["need"]
        if images and need and need.get("kind") == "visual-ok":
            self._show_images(st, need)
        if need is None:
            self.app.push_screen(FeatureScreen(st, item["task"]))
        elif not _answerable(item):
            answered = _recorded_answer(need)
            self.warn("already answered" if answered else "answer in session", "information")
        elif item["kind"] == "question":
            self.update_panel()
            focused = self.focused
            if self._form.sending and focused is not None and self._form in focused.ancestors_with_self:
                return  # Enter during a send stays put, so Send gets the focus back
            self.add_class("-answering")  # on a narrow terminal the form takes the screen
            self._form.focus_input()
        elif _needs_agterm(item) and not agterm.has_agterm(self.ws):
            self.warn("needs agterm")
        elif self._reviewing:
            self.warn("a plan review is already open")
        else:
            self._reviewing = True
            self._review(st, need)

    def action_tab(self, step: int) -> None:
        """From the list, into the form of the selected question, as Enter does."""
        if self.focused is self.query_one(DataTable) and self._form is not None:
            self.action_open(images=False)
        elif step > 0:
            self.focus_next()
        else:
            self.focus_previous()

    def leave_form(self) -> None:
        self.remove_class("-answering")
        self.query_one(DataTable).focus()

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        if isinstance(event.widget, DataTable):
            self.remove_class("-answering")
        elif (self._form is not None and self._form in event.widget.ancestors_with_self
              and not self.app.has_class("-narrow")):
            # a mouse focus on a wide screen; adding it while narrow would hide the list before the click lands
            self.add_class("-answering")

    def on_answer_form_answered(self, event: AnswerForm.Answered) -> None:
        key = (event.st["feature"], event.need["id"])
        if key in self._sending:
            return
        self._sending.add(key)
        event.form.set_sending(True)
        self._answer(event.st, event.need, event.text)

    def _answered(self, key: tuple[str, str]) -> None:
        self._sending.discard(key)
        if self._form is not None and self._form_key[:2] == key:
            self._form.set_sending(False)

    def action_jump(self) -> None:
        item = self.current()
        if item is None:
            return
        sid = asker(item)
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
        try:
            before = self._waited(st, need)
            stored, error = record_answer(st, need["id"], text)
            if stored is None:
                self._say(f"answer not recorded: {error}", "error")
                return
            if need.get("poll") or not need.get("to"):
                self._recorded(st, need, stored, before)
                return
            self._send(st, need, f"ANSWER {need['id']}: {stored}", "answer", need["id"])
        finally:
            self.app.call_from_thread(self._answered, (st["feature"], need["id"]))

    def _waited(self, st: dict, need: dict) -> bool:
        """Whether a waiter for this polled planning need runs now (before its answer is recorded)."""
        if not need.get("poll") or not flowy_waiters.planning_need(need):
            return False
        live, complete = agterm.live_snapshot()
        return answers.waiting(pathlib.Path(st["_dir"]), need, st, live, complete)

    def _recorded(self, st: dict, need: dict, stored: str, before: bool = False) -> None:
        """A polled answer is stored (on a worker thread): nothing is sent. A `tq-`, `dep-` or `budget` one starts a
        pass; any other starts an orchestrator when its asker and the recorded one are gone."""
        nid = need["id"]
        if nid.startswith(("tq-", "dep-")) or nid == "budget":
            error = agterm.trigger_tick(st)
            if error:
                self._say(f"{st['feature']}: {nid} recorded, coordinator not started: {error}", "error")
            else:
                self._say(f"{st['feature']}: {nid} recorded")
        else:
            live, complete = agterm.live_snapshot()
            done = {**need, "answer": stored}
            revived = agterm.revive(st, done, live=live, complete=complete)
            status = answers.status(st, done, live=live, complete=complete, agterm=agterm.has_agterm(st["_ws"]),
                                    fdir=pathlib.Path(st["_dir"]))
            self._say(answers.message(st["feature"], nid, status, revived, before), "error" if revived[1] else "information")
        self.app.call_from_thread(self.app.action_refresh)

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
            before = self._waited(st, need)
            stored, error = record_answer(st, need["id"], f"reviewed reviews/plan-{k}.json")
            if stored is None:
                self._say(f"review not recorded: {error}", "error")
                return
            if need.get("poll") or not need.get("to"):
                self._recorded(st, need, stored, before)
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
