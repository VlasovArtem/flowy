"""The Textual page of one task (flowy-task-view): header, stage buttons, log area. Read-only."""
from __future__ import annotations

from textual.app import App


class TaskPage(App):
    """Stub. Ids: header `#task-header`, buttons `#stage-<stage>` (stage-plan, stage-implementation, stage-validate,
    stage-review, stage-pr-review, stage-pr-fixes), log area `#log` (a RichLog). The shown stage's button has the
    class `-active`; `pinned` is the pinned stage or None; `-narrow` is set under 80 columns."""

    def __init__(self, fdir, n, pin=None, interval=2.0):
        super().__init__()
        self.fdir, self.n, self.interval = fdir, int(n), interval
        self.pinned = pin

    def refresh_now(self) -> None:
        """Reload the task's data and redraw now (what the interval timer does)."""
        raise NotImplementedError("TaskPage.refresh_now")
