"""The board's footer: textual's Footer plus, when it overflows, a More menu of its actions."""
from __future__ import annotations

from dataclasses import dataclass
from functools import partial

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.dom import DOMNode
from textual.screen import ModalScreen, Screen
from textual.widget import Widget
from textual.widgets import Button, Footer, Static

MORE = "F2 More"
MENU_KEYS = ("enter", "pageup", "pagedown", "escape")  # these keep their menu meaning in More


@dataclass(frozen=True)
class Entry:
    key: str  # as displayed
    pressed: str  # the key's name, as a key event has it
    label: str
    action: str
    namespace: DOMNode  # what the action resolves against: the focused widget, the screen or the app


def footer_entries(screen: Screen) -> list[Entry]:
    """What the footer of the screen shows and can run, one entry per action as textual's Footer has it."""
    entries: dict[str, Entry] = {}
    for node, binding, enabled, _tooltip in screen.active_bindings.values():
        if binding.show and enabled:
            entries.setdefault(binding.action, Entry(screen.app.get_key_display(binding), binding.key,
                                                     binding.description, binding.action, node))
    return list(entries.values())


class MoreButton(Static):
    def on_click(self) -> None:
        open_more(self.screen)


class BoardFooter(Widget):
    """The Footer, with "F2 More" at its right while its keys do not all fit."""

    DEFAULT_CSS = """
    BoardFooter { dock: bottom; height: 1; layout: horizontal; }
    BoardFooter > MoreButton { dock: right; width: auto; height: 1; padding: 0 1; background: $footer-background;
        color: $footer-key-foreground; text-style: bold; }
    """

    def compose(self) -> ComposeResult:
        yield Footer()
        more = MoreButton(MORE)
        more.display = False
        yield more

    def on_mount(self) -> None:
        self.watch(self.query_one(Footer), "virtual_size", self.fit)

    def on_resize(self) -> None:
        self.call_after_refresh(self.fit)

    def fit(self) -> None:
        # a Footer's virtual width is its keys', or its own width when they fit
        self.query_one(MoreButton).display = self.query_one(Footer).virtual_size.width > self.size.width


class MoreMenu(ModalScreen[Entry]):
    """The footer's actions in pages that fit the height; dismisses with the chosen one, or None."""

    DEFAULT_CSS = """
    MoreMenu { align: center middle; }
    MoreMenu > Vertical { width: 50; max-width: 100%; height: auto; background: $surface; border: solid $primary; }
    MoreMenu Button { min-width: 0; }
    MoreMenu Button.entry { width: 100%; content-align: left middle; text-align: left; }
    MoreMenu Horizontal { height: 1; }
    MoreMenu Horizontal > Button { width: auto; padding: 0; margin: 0; }
    """
    BINDINGS = [
        Binding("pageup", "page(-1)", "Previous"),
        Binding("pagedown", "page(1)", "Next"),
        Binding("escape", "cancel", "Cancel"),
    ]
    CHROME = 4  # the border, the hint and the row of page buttons

    def __init__(self, entries: list[Entry]) -> None:
        super().__init__()
        self.entries = entries
        self.first = 0  # the index of the page's first entry

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(Text("⏎ selected"))
            for i, entry in enumerate(self.entries):
                # rich Text: Textual would parse a str as its own markup
                yield Button(Text(f"{entry.key:<4} {entry.label}"), id=f"entry-{i}", classes="entry", compact=True)
            with Horizontal():
                yield Button("PgUp Previous", id="previous", compact=True)
                yield Button("PgDn Next", id="next", compact=True)
                yield Button("Cancel Esc", id="cancel", compact=True)

    def on_mount(self) -> None:
        self.show_page()

    def on_resize(self) -> None:
        focused = self.focused
        if focused and focused.has_class("entry"):
            self.first = int(focused.id.removeprefix("entry-"))  # the page that keeps it in view
        self.show_page(keep=focused)

    def per_page(self) -> int:
        return max(1, self.app.size.height - self.CHROME)

    def show_page(self, keep: Widget | None = None) -> None:
        size = self.per_page()
        self.first = self.first // size * size
        buttons = list(self.query(".entry"))
        for i, button in enumerate(buttons):
            button.display = self.first <= i < self.first + size
        self.query_one("#previous").disabled = self.first == 0
        self.query_one("#next").disabled = self.first + size >= len(buttons)
        if keep is None or not keep.display or keep.disabled:
            buttons[self.first].focus()

    def action_page(self, step: int) -> None:
        first = self.first + step * self.per_page()
        if 0 <= first < len(self.entries):
            self.first = first
            self.show_page()

    def choose(self, entry: Entry | None) -> None:
        # dismiss pops whatever is on top: a press queued behind the first would pop the screen underneath
        if self.is_current:
            self.dismiss(entry)

    def action_cancel(self) -> None:
        self.choose(None)

    def on_key(self, event: events.Key) -> None:
        """A listed key runs its entry, as a tap does. Enter and Esc are handled here rather than by their bindings:
        those are looked up when the app gets the key back, so one queued behind a closing press would act below."""
        if event.key == "enter" and isinstance(self.focused, Button):
            run = self.focused.press
        elif event.key == "escape":
            run = self.action_cancel
        else:
            entry = next((e for e in self.entries if e.pressed == event.key and e.pressed not in MENU_KEYS), None)
            if entry is None and self.is_current:
                return
            run = partial(self.choose, entry)
        event.stop()
        event.prevent_default()
        if self.is_current:
            run()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "previous":
            self.action_page(-1)
        elif event.button.id == "next":
            self.action_page(1)
        elif event.button.id == "cancel":
            self.action_cancel()
        else:
            self.choose(self.entries[int(event.button.id.removeprefix("entry-"))])


def open_more(screen: Screen) -> None:
    """Show the screen's footer actions; the chosen one runs on the screen, with the focus it had."""
    if screen is not screen.app.screen:  # a second tap on "F2 More", after the first opened the menu
        return
    entries = footer_entries(screen)
    if not entries:
        return
    focused = screen.focused

    async def chosen(entry: Entry | None) -> None:
        screen.set_focus(focused)
        if entry:
            await screen.app.run_action(entry.action, entry.namespace)

    screen.app.push_screen(MoreMenu(entries), chosen)
