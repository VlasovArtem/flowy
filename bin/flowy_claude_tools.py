"""Tool-name table of lean Claude sessions (ADR 0052). Stub: the table and the helpers come with the code."""

TABLE: dict[str, list[str]] = {}
CACHE_5M_KINDS: tuple = ()


def lean(kind, name, permissions):
    """{"tools": "A,B", "slash": bool, "mcp": bool} for `spawn:<name>` / `action:<name>`, None without an entry."""
    return None


def budget_capped(text):
    """True when `text` is the output of a session ended by --max-budget-usd."""
    return False
