"""The cleanup dialog of a feature: what `flowy-state cleanup --dry-run` lists, then that very run."""
from __future__ import annotations

import json
import os
import subprocess

from rich import box
from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from theme import NARROW_COLS

from .close import TIMEOUT, failure, run_state
from .confirm import HINT, ButtonRow


NOT_WRITTEN = "the cleanup status was not written"  # flowy-state's stderr when state.json kept the old one


def printable(value) -> str:
    """File names and reasons without control characters or undecodable bytes."""
    return "".join(c if c.isprintable() else "?" for c in str(value))


def _raise(error: OSError) -> None:
    raise error


def disk_size(path: str) -> str:
    """The size of the files under path, `unknown` when any of it cannot be read. Blocks: call from a worker."""
    total = 0
    try:
        for folder, dirs, files in os.walk(path, onerror=_raise):
            links = [d for d in dirs if os.path.islink(os.path.join(folder, d))]  # listed, never walked
            total += sum(os.lstat(os.path.join(folder, name)).st_size for name in (*files, *links))
    except (OSError, ValueError):
        return "unknown"
    for unit in ("B", "KB", "MB"):
        if total < 1024:
            return f"{total:.0f} {unit}" if unit == "B" else f"{total:.1f} {unit}"
        total /= 1024
    return f"{total:.1f} GB"


def read_plan(stdout: str) -> dict | None:
    """The dry-run JSON with its hash and items, None when it is not one."""
    try:
        plan = json.loads(stdout)
        return plan if plan["hash"] and all(i["kind"] and i["action"] for i in plan["items"]) else None
    except (ValueError, KeyError, TypeError):
        return None


def listed(items: list[dict]) -> list[dict]:
    """What the run would touch or keeps; a gone branch has nothing left, a gone worktree has its record."""
    return [i for i in items if i["action"] != "gone" or i["kind"] == "worktree"]


def owner(item: dict) -> str:
    return "feature" if item.get("task") is None else printable(item["task"])


def blocked_prefixes(items: list[dict]) -> set[str]:
    """How the run's `skipped` line starts for each item the dry-run already listed as blocked."""
    return {" ".join(filter(None, ["skipped", "feature" if i.get("task") is None else f"task {owner(i)}",
                                   printable(i["kind"]), printable(i.get("target") or "")]))
            for i in items if i["action"] == "blocked"}


def unfinished(stdout: str, blocked: set[str]) -> list[str]:
    """The result lines of a run that did not delete cleanly, without the known blocked items."""
    return [line for line in stdout.splitlines()
            if line.startswith("failed ") or (line.startswith("deleted ") and ": " in line)
            or (line.startswith("skipped ")
                and not any(line == p or line.startswith((f"{p} ", f"{p}:")) for p in blocked))]


def items_table(items: list[dict], sizes: dict[str, str], narrow: bool = False) -> Table:
    """One row per item; on a narrow terminal each is a block of full-width lines, so nothing is cut off."""
    if narrow:
        table = Table(box=None, show_header=False, expand=True, pad_edge=False)
        table.add_column(overflow="fold")
    else:
        table = Table(box=box.SIMPLE_HEAD, expand=True, pad_edge=False)
        table.add_column("TASK", no_wrap=True)
        table.add_column("KIND", no_wrap=True)
        table.add_column("PATH OR BRANCH", ratio=1, overflow="fold")
        table.add_column("SIZE", no_wrap=True)
        table.add_column("ACTION", no_wrap=True)
    for item in items:
        target = [printable(item.get("target"))]
        if item.get("reason"):
            target.append(f"  {printable(item['reason'])}")
        if item.get("ignored"):
            target.append(f"  ignored files, deleted too: {', '.join(map(printable, item['ignored']))}")
        size = sizes.get(item.get("target"), "") if item["kind"] == "worktree" else ""
        kind, action = printable(item["kind"]), printable(item["action"])
        if narrow:
            who = owner(item) if item.get("task") is None else f"task {owner(item)}"
            head = " · ".join(filter(None, [who, kind, size, action]))
            table.add_row(Text("\n".join([head, *target, ""])))
        else:
            table.add_row(Text(owner(item)), Text(kind), Text("\n".join(target)), Text(size), Text(action))
    return table


class CleanupDialog(ModalScreen[bool]):
    """Dismisses with True after a cleanup ran, False otherwise; nothing runs without the hash on screen."""

    DEFAULT_CSS = """
    CleanupDialog { align: center middle; }
    CleanupDialog .hint { width: 100%; text-align: right; color: $text-muted; }
    CleanupDialog #busy, CleanupDialog #error-box { display: none; }
    CleanupDialog #error-box { height: auto; max-height: 5; }
    CleanupDialog #error { color: $error; }
    CleanupDialog #title { color: $error; text-style: bold; }
    """
    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("ctrl+s", "confirm", "Confirm"),
    ]

    def __init__(self, st: dict) -> None:
        super().__init__()
        self.st = st
        self.digest: str | None = None  # of the dry-run on screen
        self.running = False
        self.ran = False
        self.recorded = False  # the last run ended cleanly and wrote the status
        self.items: list[dict] = []
        self.sizes: dict[str, str] = {}

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            with VerticalScroll(classes="body"):
                yield Static(Text(f"Clean up {self.st['feature']}?"), id="title")
                yield Static("Nothing below is deleted until you confirm.\n")
                yield Static("", id="items")
            with Vertical(classes="fixed"):
                yield Static("", id="busy")
                with VerticalScroll(id="error-box"):
                    yield Static("", id="error")
                yield Static(HINT, classes="hint")
                with ButtonRow(classes="buttons"):
                    yield Button("Cancel Esc", id="cancel")
                    yield Button("Clean up ⌃s", id="confirm", variant="error", disabled=True)

    def on_mount(self) -> None:
        self.reload()

    def show(self, selector: str, content: str | Table) -> None:
        widget = self.query_one(selector, Static)
        widget.update(Text(content) if isinstance(content, str) else content)
        if selector == "#busy":
            widget.display = bool(content)
        elif selector == "#error":
            widget.parent.display = bool(content)

    def reload(self) -> None:
        """Run the dry-run again; until it answers there is no hash to confirm."""
        self.digest = None
        self.items = []
        self.query_one("#confirm", Button).disabled = True
        self.show("#items", "loading…")
        self.show("#error", "")
        self._dry_run()

    @work(thread=True)
    def _dry_run(self) -> None:
        done, why = run_state(self.st, "cleanup", "--dry-run", "--json", timeout=TIMEOUT)
        # exit 1: a git or GitHub call failed, its items are blocked and the others can still be cleaned
        plan = read_plan(done.stdout) if done and done.returncode in (0, 1) else None
        sizes = {i["target"]: disk_size(i["target"])
                 for i in (plan or {}).get("items", []) if i["kind"] == "worktree"}
        self.app.call_from_thread(self._dry_ran, done, why, plan, sizes)

    def _dry_ran(self, done: subprocess.CompletedProcess | None, why: str, plan: dict | None, sizes: dict) -> None:
        if not self.is_attached:
            return
        if plan is None:
            self.show("#items", "")
            self.show("#error", why or failure(done))
            return
        items = listed(plan["items"])
        warnings = [printable(w) for w in plan.get("warnings") or []]
        if not items and done.returncode == 0:
            self.app.notify("\n".join(["nothing left to clean", *warnings]), markup=False)
            self.dismiss(self.ran)
            return
        self.items, self.sizes = items, sizes
        self.show_items()
        self.show("#error", "\n".join(filter(None, [*warnings, done.stderr.strip()])))
        if any(i["action"] != "blocked" for i in items):
            self.digest = plan["hash"]
            self.query_one("#confirm", Button).disabled = False

    def show_items(self) -> None:
        if self.items:
            self.show("#items", items_table(self.items, self.sizes, self.app.size.width < NARROW_COLS))

    def on_resize(self) -> None:
        self.show_items()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "confirm":
            self.action_confirm()
        else:
            self.action_cancel()

    def action_cancel(self) -> None:
        if self.running:
            self.notify("cleaning: wait for the result", severity="warning", markup=False)
        else:
            self.dismiss(self.ran)

    def set_running(self, running: bool) -> None:
        self.running = running
        for button in self.query(Button):
            button.disabled = running
        self.show("#busy", "cleaning…" if running else "")

    def action_confirm(self) -> None:
        if self.running or self.digest is None:
            return
        self.set_running(True)
        self.show("#error", "")
        self._run(self.digest)

    @work(thread=True)
    def _run(self, digest: str) -> None:
        done, why = run_state(self.st, "cleanup", "--expect", digest, timeout=TIMEOUT)
        self.app.call_from_thread(self._ran, done, why)

    def _ran(self, done: subprocess.CompletedProcess | None, why: str) -> None:
        self.set_running(False)
        # a timeout or exit 1 may have deleted some of the items
        self.ran = self.ran or done is None or done.returncode in (0, 1)
        self.recorded = bool(done) and done.returncode == 0 and NOT_WRITTEN not in done.stderr
        if done and done.returncode == 0:
            skipped = unfinished(done.stdout, blocked_prefixes(self.items))
            if skipped:
                self.app.notify("\n".join([f"cleaned up {self.st['feature']}, but not everything:", *skipped]),
                                severity="warning", markup=False)
            else:
                self.app.notify(f"cleaned up {self.st['feature']}", markup=False)
            if done.stderr.strip():  # e.g. the log could not be written
                self.app.notify(done.stderr.strip()[-300:], severity="warning", markup=False)
            self.dismiss(True)
        elif done and done.returncode == 3:
            self.notify("plan changed since dry-run: review it again", severity="warning", markup=False)
            self.reload()
        elif done and done.returncode == 1:
            lines = [*unfinished(done.stdout, blocked_prefixes(self.items)), done.stderr.strip()]
            self.show("#error", "\n".join(filter(None, lines)) or failure(done))
        else:
            self.show("#error", why or failure(done))
