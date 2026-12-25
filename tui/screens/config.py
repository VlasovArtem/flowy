"""The board's config screen (stub: the screen is not implemented yet)."""
from __future__ import annotations

from .base import FlowyScreen
from .confirm import ConfirmDialog


class ConfigEditDialog(ConfirmDialog):
    """Stub."""


class ConfigScreen(FlowyScreen):
    """Stub."""

    def __init__(self, ws: str) -> None:
        super().__init__()
        self.ws = ws

    @staticmethod
    def save_args(key: str, value: str, level: str, ws: str, hashes: dict) -> list[str]:
        return []
