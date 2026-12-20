"""A replacement for Textual's `wait_for_idle` in board tests: wait on messages, not on CPU idle (ADR 0035).

Reads Textual internals (see `Screen._on_idle`, `Screen._on_timer_update`, `Widget._check_refresh`).
"""
import asyncio

from textual._context import active_app
from textual.app import App
from textual.widgets import Button

POLL = 0.002
QUIET_PASSES = 2  # in a row: one pass can miss a message that is between two queues


async def wait_for_idle(min_sleep: float = 0, max_sleep: float = 1) -> None:
    """Return once the app and the current screen have nothing queued or pending; give up after `max_sleep`.

    `min_sleep` is accepted for Textual's signature and not used.
    """
    app = active_app.get()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max_sleep
    quiet = 0
    while quiet < QUIET_PASSES and loop.time() < deadline and not app._exception_event.is_set():
        await asyncio.sleep(POLL)
        quiet = quiet + 1 if await _quiet_pass(app, deadline - loop.time()) else 0


async def _quiet_pass(app, timeout: float) -> bool:
    """Let every node handle what it has queued, then return True when nothing is left to do."""
    if not app.screen_stack:
        return False
    screen = app.screen
    done = asyncio.Event()
    waiting = 0

    def handled() -> None:
        nonlocal waiting
        waiting -= 1
        if not waiting:
            done.set()

    for node in (app, *screen.walk_children(with_self=True)):
        if node.call_later(handled):
            waiting += 1
    if waiting:
        try:
            await asyncio.wait_for(done.wait(), max(timeout, 0))
        except TimeoutError:  # a node is busy, or was removed with our callback still queued
            return False
    # walk again: handling the queues may have replaced the screen or mounted widgets
    if app._resize_event is not None and app._resize_timer is not None:
        return False  # Textual forwards a terminal resize to the screen from a timer
    screen = app.screen
    if screen._dirty_widgets or _pending(screen):
        screen._on_timer_update()  # do not wait for the 60 Hz refresh timer (`Pilot.pause` calls this too)
        return False
    return screen.is_mounted and not screen._callbacks and not screen._dirty_widgets and not any(
        _pending(node) for node in (app, *screen.walk_children(with_self=True)))


def _busy(node) -> bool:
    """Handling a message now: its running pump is not blocked on the queue."""
    task = node._task
    return (task is not None and not task.done() and task is not asyncio.current_task()
            and not node._message_queue.ready_event._waiters)


def _pending(node) -> bool:
    if isinstance(node, Button) and node.has_class("-active"):
        return True  # still in its press effect: it ignores Enter until the effect ends
    if _busy(node) or node._message_queue.qsize() or node._pending_message is not None or node._next_callbacks:
        return True
    if isinstance(node, App):
        return node._recompose_required  # the only one of these flags that an app has
    return node._layout_required or node._scroll_required or node._repaint_required or node._recompose_required
