"""Checks of the workspace commands in flowy.yaml: allow-rule safe and resolvable from a task worktree.

Runs no command. check() raises YamlLoadError or OSError when the yaml cannot be read.
"""
import os
import pathlib
import shutil
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from flowy_links import load_yaml_json  # noqa: E402

KEYS = ("build", "lint", "unit", "integration", "test_one")
OPERATORS = ("'", '"', "|", "&&", ";", "$(", "`", "(")
QUOTE_PROBLEM = "command has a quote or shell operator, so its allow rule would be broken"
QUOTE_FIX = "use a tracked script (e.g. scripts/build.sh) and put its path in flowy.yaml"
BLANK_PROBLEM = "prefix before '{' is empty, cannot build an allow rule"
BLANK_FIX = "start the command with a tool name"
ABS_FIX = "use a tracked relative path"


def _real(path):
    return os.path.realpath(path)


def _inside(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


class _Git:
    """Tracked-on-base lookups in one checkout; reason is set when git cannot answer."""

    def __init__(self, repo, base):
        self.repo, self.base = str(repo), base
        self.ref = None
        self.reason = None
        self._resolved = False

    def _git(self, *args):
        return subprocess.run(["git", "-C", self.repo, *args], capture_output=True, text=True)

    def _resolve(self):
        self._resolved = True
        try:
            probe = self._git("rev-parse", "--git-dir")
            if probe.returncode != 0:
                self.reason = (probe.stderr or "").strip() or "not a git repository"
                return
            for ref in (self.base, "HEAD"):
                if ref and self._git("rev-parse", "--verify", "-q", f"{ref}^{{commit}}").returncode == 0:
                    self.ref = ref
                    return
        except OSError as err:
            self.reason = str(err)

    def tracked(self, rel):
        """True/False, or None when git cannot answer (see reason)."""
        if not self._resolved:
            self._resolve()
        if self.reason:
            return None
        if self.ref is None:
            return False
        try:
            return self._git("cat-file", "-e", f"{self.ref}:{rel}").returncode == 0
        except OSError as err:
            self.reason = str(err)
            return None


def _text_of(value):
    """(text, None) or (None, problem) for one command value."""
    if value is None:
        return None, "no command"
    if isinstance(value, str):
        return (value, None) if value.strip() else (None, "no command")
    if isinstance(value, dict):
        run, pkgs = value.get("run"), value.get("pkgs")
        if run and pkgs:
            return None, "unsupported command shape"
        text = run or pkgs
        if text is None:
            return None, "no command"
        if not isinstance(text, str):
            return None, "unsupported command shape"
        return (text, None) if text.strip() else (None, "no command")
    return None, "unsupported command shape"


def _check_text(key, text, repo, checkouts, git, which_dirs):
    """The first FAIL or WARN of one command text, or None."""
    prefix = text.split("{", 1)[0] if "{" in text else text
    if any(op in prefix for op in OPERATORS):
        return ("FAIL", key, QUOTE_PROBLEM, QUOTE_FIX)
    if "{" in text and not prefix.strip():
        return ("FAIL", key, BLANK_PROBLEM, BLANK_FIX)
    tokens = prefix.split()
    if not tokens:
        return None
    token = tokens[0]
    if token.startswith("/"):
        return _outside_finding(key, _real(token), checkouts, which_dirs)
    if "/" in token:
        norm = os.path.normpath(token)
        real = _real(os.path.join(str(repo), token))
        if norm.startswith("..") or not _inside(real, _real(repo)):
            return ("FAIL", key, f"{token} escapes the repo checkout, so a task worktree does not have it", ABS_FIX)
        return _tracking_finding(key, token, norm, git)
    if shutil.which(token):
        return None
    return _tracking_finding(key, token, token, git, bare=True)


def _outside_finding(key, real, checkouts, which_dirs):
    for root in list(checkouts) + list(which_dirs):
        if _inside(real, root):
            return ("FAIL", key, f"absolute path {real} points into a repo checkout or a task worktree, "
                    "which changes or is removed", ABS_FIX)
    return None


def _tracking_finding(key, token, rel, git, bare=False):
    tracked = git.tracked(rel)
    if tracked is None:
        return ("WARN", key, f"cannot check tracking: {git.reason}", "")
    if tracked:
        return None
    if bare:
        return ("FAIL", key, f"{token} is not on PATH and not tracked in git, so a task worktree cannot run it",
                "track the script, or use a command on PATH")
    return ("FAIL", key, f"{token} is not tracked on the base branch, so a task worktree does not have it",
            "track the script (git add and commit it), or use a command on PATH")


def entries_of(commands):
    """[(key, value)] of the configured commands mapping: the fixed keys, then generate.<name>."""
    if not isinstance(commands, dict):
        return []
    entries = [(k, commands[k]) for k in KEYS if k in commands and commands[k] is not None]
    generate = commands.get("generate")
    if isinstance(generate, list):
        for i, g in enumerate(generate):
            name = g.get("name") if isinstance(g, dict) else None
            entries.append((f"generate.{name or i}", g))
    elif generate is not None:
        entries.append(("generate", 0))  # not a list: reported as an unsupported shape
    return entries


def check(workspace_yaml, repo, linked_repos, base):
    """[(level, key, problem, fix)] of the commands in workspace_yaml; level is FAIL or WARN."""
    data = load_yaml_json(pathlib.Path(workspace_yaml))
    commands = data.get("commands")
    if commands is None:
        return []
    if not isinstance(commands, dict):
        return [("WARN", "commands", "unsupported shape", "")]
    entries = entries_of(commands)

    checkouts = []
    for r in [repo, *linked_repos]:
        if r and pathlib.Path(r).is_dir():
            real = _real(r)
            if real not in checkouts:
                checkouts.append(real)
    worktrees = [_real(os.path.join(os.path.dirname(c), ".worktrees")) for c in checkouts]
    git = _Git(repo, base)

    findings = []
    for key, value in entries:
        text, problem = _text_of(value)
        if text is None:
            findings.append(("WARN", key, problem, ""))
            continue
        found = _check_text(key, text, repo, checkouts, git, worktrees)
        if found:
            findings.append(found)
    return findings
