"""Stdlib-only GitHub link helpers for tui/board.py."""
from __future__ import annotations

import re
import subprocess
import sys

REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
PR_URL_RE = re.compile(r"^https?://github\.com/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/pull/(\d+)/?$")
_OPENERS = {"darwin": "open", "linux": "xdg-open"}


def esc(value: object) -> str:
    """Stdlib mirror of rich.markup.escape: value is shown literally inside markup."""
    out = re.sub(r"(\\*)(\[[a-zA-Z@/#])", lambda m: m.group(1) * 2 + "\\" + m.group(2), str(value))
    if out.endswith("\\") and not out.endswith("\\\\"):
        out += "\\"
    return out


def repo_ok(repo: object) -> bool:
    """Return True if repo is a valid GitHub owner/name string."""
    return isinstance(repo, str) and bool(REPO_RE.fullmatch(repo))


def _pos_int(value: object) -> int | None:
    """Coerce positive integer or digit string to int, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.isascii() and value.isdigit():
        num = int(value)
        return num if num > 0 else None
    return None


def pr_number(value: object) -> int | None:
    """The number of a stored `pr`, which older state files hold as a digit string or a pull request URL."""
    m = PR_URL_RE.fullmatch(str(value))
    return _pos_int(m.group(1) if m else value)


def issue_url(repo: object, n: object) -> str | None:
    """Return GitHub issue URL for valid repo and positive issue number."""
    num = _pos_int(n)
    if not repo_ok(repo) or num is None:
        return None
    return f"https://github.com/{repo}/issues/{num}"


def pr_url(repo: object, n: object) -> str | None:
    """Return GitHub pull request URL for valid repo and positive PR number."""
    num = _pos_int(n)
    if not repo_ok(repo) or num is None:
        return None
    return f"https://github.com/{repo}/pull/{num}"


def _link(url: str | None, text: str) -> str:
    """Escape text and wrap it in Rich [link=...] markup when url is an https one."""
    return f"[link={url}]{esc(text)}[/link]" if url and url.startswith("https://") else esc(text)


def feature_cell(feat: dict | None) -> str:
    """Render feature issue badge with Rich link markup when repo is valid."""
    f = feat or {}
    num = _pos_int(f.get("issue"))
    if num is None:
        return ""
    return _link(issue_url(f.get("github_repo"), num), f"#{num}")


def task_cell(task: dict | None, repo: object) -> str:
    """Render task Tasks / PR cell with Rich link markup or plain fallback."""
    t = task or {}
    pr_num = _pos_int(t.get("pr"))
    issue_num = _pos_int(t.get("issue"))
    if pr_num is not None and issue_num is not None:
        return f"{_link(pr_url(repo, pr_num), f'PR #{pr_num}')} {_link(issue_url(repo, issue_num), f'#{issue_num}')}"
    if pr_num is not None:
        return _link(pr_url(repo, pr_num), f"#{pr_num}")
    if issue_num is not None:
        return _link(issue_url(repo, issue_num), f"#{issue_num}")
    return esc(t.get("branch") or "-")


def _detail_line(label: str, num: int | None, url: str | None) -> str | None:
    if num is None:
        return None
    return f"{label}: [link={url}]{url}[/link]" if url else f"{label}: #{num}"


def detail_links(kind: str, feat: dict | None, task: dict | None = None) -> list[str]:
    """Return Rich-formatted detail lines for issue and PR links."""
    f = feat or {}
    repo = f.get("github_repo")
    lines: list[str] = []
    if kind == "feature":
        num = _pos_int(f.get("issue"))
        ln = _detail_line("Issue", num, issue_url(repo, num))
        if ln:
            lines.append(ln)
    elif kind == "task":
        t = task or {}
        pr_num = _pos_int(t.get("pr"))
        issue_num = _pos_int(t.get("issue"))
        for label, num, url in (
            ("PR", pr_num, pr_url(repo, pr_num)),
            ("Issue", issue_num, issue_url(repo, issue_num)),
        ):
            ln = _detail_line(label, num, url)
            if ln:
                lines.append(ln)
    return lines


def primary_url(kind: str, feat: dict | None, task: dict | None = None) -> str | None:
    """Return the primary URL for a feature (issue) or task (PR else issue)."""
    f = feat or {}
    repo = f.get("github_repo")
    if kind == "feature":
        return issue_url(repo, f.get("issue"))
    if kind == "task":
        t = task or {}
        return pr_url(repo, t.get("pr")) or issue_url(repo, t.get("issue"))
    return None


def open_url(url: str | None, platform: str | None = None, popen=subprocess.Popen) -> bool:
    """Launch url via the OS opener without blocking; return False on error or unsupported OS."""
    if not url:
        return False
    plat = platform if platform is not None else sys.platform
    opener = _OPENERS.get(plat)
    if not opener:
        return False
    try:
        popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False
