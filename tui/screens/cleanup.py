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

from .close import TIMEOUT, failure, run_state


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


def items_table(items: list[dict], sizes: dict[str, str]) -> Table:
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
        task = item.get("task")
        size = sizes.get(item.get("target"), "") if item["kind"] == "worktree" else ""
        table.add_row(Text("feature" if task is None else printable(task)), Text(printable(item["kind"])),
                      Text("\n".join(target)), Text(size), Text(printable(item["action"])))
    return table


class CleanupDialog(ModalScreen[bool]):
    """Dismisses with True after a cleanup ran, False otherwise; nothing runs without the hash on screen."""

    DEFAULT_CSS = """
    CleanupDialog { align: center middle; }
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
                with Horizontal(classes="buttons"):
                    yield Button("Cancel", id="cancel")
                    yield Button("Clean up", id="confirm", variant="error", disabled=True)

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
        self.show("#items", items_table(items, sizes))
        self.show("#error", "\n".join(filter(None, [*warnings, done.stderr.strip()])))
        if any(i["action"] != "blocked" for i in items):
            self.digest = plan["hash"]
            self.query_one("#confirm", Button).disabled = False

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
        if done and done.returncode == 0:
            self.app.notify(f"cleaned up {self.st['feature']}", markup=False)
            if done.stderr.strip():  # e.g. the log could not be written
                self.app.notify(done.stderr.strip()[-300:], severity="warning", markup=False)
            self.dismiss(True)
        elif done and done.returncode == 3:
            self.notify("plan changed since dry-run: review it again", severity="warning", markup=False)
            self.reload()
        else:
            self.show("#error", why or failure(done))
