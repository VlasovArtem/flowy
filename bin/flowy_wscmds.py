"""Checks of the workspace commands in flowy.yaml: allow-rule safe and resolvable from a task worktree.

Runs no command. check() raises YamlLoadError or OSError when the yaml cannot be read.
"""
import os
import pathlib
import re
import shutil
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from flowy_links import load_yaml_json  # noqa: E402
import flowy_config  # noqa: E402

KEYS = ("build", "lint", "unit", "integration", "test_one")
OPERATORS = ("'", '"', "|", "&&", ";", "$(", "`", "(")
QUOTE_PROBLEM = "command has a quote or shell operator, so its allow rule would be broken"
QUOTE_FIX = "use a tracked script (e.g. scripts/build.sh) and put its path in flowy.yaml"
BLANK_PROBLEM = "prefix before '{' is empty, cannot build an allow rule"
BLANK_FIX = "start the command with a tool name"
ABS_FIX = "use a tracked relative path"
ENV_ASSIGN = re.compile(r"^[A-Za-z_]\w*=")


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
            for ref in (f"origin/{self.base}" if self.base else None, self.base, "HEAD"):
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
    """([texts], None) or (None, problem) for one command value; run and pkgs are both checked."""
    if value is None:
        return None, "no command"
    if isinstance(value, str):
        texts = [value]
    elif isinstance(value, dict):
        texts = [v for v in (value.get("run"), value.get("pkgs")) if v]
        if not texts:
            return None, "no command"
    else:
        return None, "unsupported command shape"
    if not all(isinstance(t, str) for t in texts) or any("\0" in t for t in texts):
        return None, "unsupported command shape"
    texts = [t for t in texts if t.strip()]
    return (texts, None) if texts else (None, "no command")


def _check_text(key, text, repo, checkouts, git, which_dirs):
    """The first FAIL or WARN of one command text, or None."""
    templated = "{pkgs}" in text or "{name}" in text
    prefix = text.split("{", 1)[0] if templated else text
    if any(op in prefix for op in OPERATORS):
        return ("FAIL", key, QUOTE_PROBLEM, QUOTE_FIX)
    if templated and not prefix.strip():
        return ("FAIL", key, BLANK_PROBLEM, BLANK_FIX)
    tokens = prefix.split()
    while tokens and ENV_ASSIGN.match(tokens[0]):
        tokens.pop(0)
    if not tokens:
        return None
    token = os.path.expanduser(tokens[0])
    if token.startswith("/"):
        # a symlink inside a checkout (.venv/bin/python) may point out: test the lexical and parent-resolved forms too
        forms = {_real(token), os.path.join(_real(os.path.dirname(token)), os.path.basename(token)),
                 os.path.normpath(token)}
        for form in sorted(forms):
            found = _outside_finding(key, form, checkouts, which_dirs)
            if found:
                return found
        return None
    if "/" in token:
        norm = os.path.normpath(token)
        real = _real(os.path.join(str(repo), token))
        if norm == ".." or norm.startswith(".." + os.sep):
            return ("FAIL", key, f"{token} escapes the repo checkout, so a task worktree does not have it", ABS_FIX)
        if not _inside(real, _real(repo)):  # a symlink pointing out: checked like an absolute path
            return _outside_finding(key, real, checkouts, which_dirs) or _tracking_finding(key, token, norm, git)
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
        seen = set()
        for i, g in enumerate(generate):
            name = g.get("name") if isinstance(g, dict) else None
            if name and name in seen:
                continue  # flowy-run resolves a duplicate name to the first entry
            seen.add(name)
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
    worktrees.extend(_real(q) for q in flowy_config.worktree_parents(pathlib.Path(workspace_yaml).resolve().parent))
    git = _Git(repo, base)

    findings = []
    for key, value in entries:
        texts, problem = _text_of(value)
        if texts is None:
            findings.append(("WARN", key, problem, ""))
            continue
        for text in texts:
            found = _check_text(key, text, repo, checkouts, git, worktrees)
            if found:
                findings.append(found)
                break
    return findings


BREAKING = (*OPERATORS, ")", "\n")
BAN = ("Use single test files while working; never a full serial `unittest discover`. Leave full suites to the "
       "validate step (its gate included) unless you edit a helper that many test files use.")


UNSAFE_SUITE = (*BREAKING, ">", "<", "&", "||")


def _safe_suite(command):
    """A full-suite command: no shell operator, redirection or background anywhere (also after a template)."""
    return bool(command.strip()) and not any(t in command for t in UNSAFE_SUITE)


def _safe(command):
    head = command.partition("{")[0] if ("{pkgs}" in command or "{name}" in command) else command
    return bool(command.strip()) and not any(t in head for t in BREAKING)


def grant(command, quiet=False):
    """The allow entry of a workspace command; a `{pkgs}` command is allowed by its prefix. None: no rule."""
    placeholders = "{pkgs}" in command or "{name}" in command
    head = command.partition("{")[0] if placeholders else command
    if not command.strip() or any(t in head for t in BREAKING):
        words = head.split()
        word = words[0] if words else ""
        if word and not ENV_ASSIGN.match(word) and not any(t in word for t in BREAKING):
            return f"Bash({word} *)"
        if not quiet:
            print(f"warning: no allow rule for workspace command {command!r}", file=sys.stderr)
        return None
    if not placeholders:
        return f"Bash({command})"
    return f"Bash({head}*)" if head.strip() else None


def _forms(value):
    """(run, pkgs) strings of one command value; blank or absent ones are ''."""
    if isinstance(value, str):
        value = {"run": value}
    if not isinstance(value, dict):
        return "", ""
    return tuple(v if isinstance(v, str) and v.strip() and "\0" not in v else "" for v in
                 (value.get("run"), value.get("pkgs")))


def _test_one(commands):
    run, pkgs = _forms(commands.get("test_one"))
    return pkgs or run


def test_lines(commands):
    """Brief lines naming the test commands of the `commands` mapping."""
    if not isinstance(commands, dict):
        return []
    lines = []
    one = _test_one(commands)
    if one and grant(one, quiet=True):  # a command no rule can allow is not advertised
        lines.append(f"Run one test with: `{one}`")
    named = []
    for key in ("unit", "integration"):
        run, _ = _forms(commands.get(key))
        if run and "{" not in run and _safe_suite(run):
            named.append(f"`{run}`")
    if named:
        lines.append(f"Full suites: {', '.join(named)}.")
        lines.append(BAN)
    return lines


def test_grants(commands, role):
    """Allow rules of the test commands for a role."""
    if role not in ("implementer", "fixer", "coordinator") or not isinstance(commands, dict):
        return []
    rules = []
    one = _test_one(commands)
    if one and (role != "coordinator" or _safe(one)):
        rules.append(grant(one))
    for key in ("unit", "integration"):
        for text in _forms(commands.get(key)):
            if text and _safe_suite(text.replace("{pkgs}", "x").replace("{name}", "x")):
                rules.append(grant(text))
    out = []
    for r in rules:
        if r and r not in out:
            out.append(r)
    return out


def main(argv):
    if len(argv) < 3 or argv[1] not in ("lines", "grants"):
        print("usage: flowy_wscmds.py lines <flowy.yaml> | grants <flowy.yaml> <role>", file=sys.stderr)
        return 2
    try:
        commands = (load_yaml_json(pathlib.Path(argv[2])) or {}).get("commands")
    except Exception:
        return 0
    if not isinstance(commands, dict):
        return 0
    out = test_lines(commands) if argv[1] == "lines" else test_grants(commands, argv[3] if len(argv) > 3 else "")
    for line in out:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
