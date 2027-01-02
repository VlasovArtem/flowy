"""Tool-name table of lean Claude sessions (ADR 0052).

Kept apart from the permission grants: `--tools` limits what a session can use, `--allowedTools` what it may use unasked.
"""
import sys

_EDIT = ["Read", "Grep", "Glob", "Edit", "Write", "Bash"]
_READ = ["Read", "Grep", "Glob", "Write", "Bash"]

TABLE: dict[str, list[str]] = {
    "spawn:coordinator": _EDIT + ["Agent", "Skill", "SendMessage", "TaskStop", "Monitor"],
    "spawn:implementer": list(_EDIT),
    "spawn:fixer": list(_EDIT),
    "spawn:reviewer": list(_READ),
    "need:orchestrator": ["Read", "Grep", "Glob"],
    "action:decider": ["Read", "Grep", "Glob", "Write"],
    "action:tests": list(_EDIT),
    "action:implement": list(_EDIT),
    "action:fix": list(_EDIT),
    "action:pr-fix": list(_EDIT),
    "action:review": list(_READ),
    "action:verify": list(_READ),
}
# profiles whose brief loads a skill keep slash commands
SKILL_PROFILES = {"spawn:coordinator"}
CACHE_5M_KINDS: tuple = ("decider", "tests", "review", "verify")

# the stable substring of the cap ending output (pinned in tests/fixtures/claude-tools.json)
_MARKER = "Exceeded USD budget"


def lean(kind, name, permissions):
    """{"tools": "A,B", "slash": bool, "mcp": bool} for `spawn:<name>` / `action:<name>`, None without an entry."""
    key = f"{kind}:{name}"
    names = TABLE.get(key)
    if not names:
        return None
    return {"tools": ",".join(names), "slash": key in SKILL_PROFILES,
            "mcp": any(str(p).startswith("mcp__") for p in permissions or [])}


def budget_capped(text):
    """True when `text` is the output of a session ended by --max-budget-usd."""
    return _MARKER in (text or "")


def main(argv):
    if len(argv) >= 3 and argv[1] == "spawn":
        found = lean("spawn", argv[2], argv[3:])
        if found:
            print(f"FLOWY_CLAUDE_LEAN=1 FLOWY_CLAUDE_TOOLS={found['tools']} "
                  f"FLOWY_CLAUDE_SLASH={int(found['slash'])} FLOWY_CLAUDE_MCP={int(found['mcp'])}")
        return 0
    if len(argv) >= 2 and argv[1] == "capped":
        return 0 if budget_capped(sys.stdin.read()) else 1
    print("usage: flowy_claude_tools.py spawn <profile> [perm ...] | capped", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
