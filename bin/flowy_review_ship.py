"""Single-provider review in the ship step: newest attempts, gate decision, PR section, acceptance digest.

Pure module: reads the `.run/revmux-<round>*.json` summaries only. Not implemented yet (stubs).
"""
import re

ROUND = re.compile(r"^revmux-(r\d+)(-.*)?\.json$")
OPEN = "<!-- flowy:review-gap -->"
CLOSE = "<!-- /flowy:review-gap -->"


def newest_attempts(run_dir):
    """{round: (path, summary)} of the newest attempt of every round."""
    return {}


def section(attempts):
    """The marked PR body section; "" when no round is degraded."""
    return ""


def with_section(body, section):
    """`body` with the marked section replaced, appended, or (section "") removed."""
    return body


def digest(paths):
    """sha256 over the sorted (name, bytes) of the given summary files."""
    return ""


def gate(task_level, attempts, accepted_digest, away):
    """(decision, message): decision is `ship`, `blocked` or `draft-note`."""
    return ("ship", "")


def away_ok(ws_dir):
    """True when an away grant is active for this workspace."""
    return False
