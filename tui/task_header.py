"""The task header shared by the task page and the board's Task screen (one line wide, two lines narrow)."""
from __future__ import annotations

from textual.widgets import Static


class TaskHeader(Static):
    """Renders the `flowy_task_view.header()` dict. Stub: renders nothing yet."""

    def __init__(self, fields: dict | None = None, **kwargs):
        super().__init__("", **kwargs)
        self.fields: dict = dict(fields or {})

    def update_fields(self, fields: dict) -> None:
        raise NotImplementedError("TaskHeader.update_fields")
