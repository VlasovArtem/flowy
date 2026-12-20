"""A replacement for Textual's `wait_for_idle` in board tests: wait on messages, not on CPU idle (ADR 0035)."""


async def wait_for_idle(min_sleep: float = 0, max_sleep: float = 1) -> None:
    """Return once the app and the current screen have nothing queued or pending."""
