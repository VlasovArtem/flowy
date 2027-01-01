"""Portable paths in shared records (ADR 0077). Standard library only.

`to_portable(text, roots)` writes a path below the task worktree, the repo, the features folder or the engine as
$WORKTREE, $REPO, $FEATURES, $FLOWY and one below the home directory as ~/...; the longest root wins, and a root
matches only at a path boundary. `from_portable` reverses it for a reader.

Tokens are data: no engine code builds a path to write or delete from them.
"""
import os
import pathlib
import re

ENGINE = pathlib.Path(__file__).resolve().parent.parent
_MAC_LINKS = ("/var", "/tmp", "/etc")
TOKENS = ("$WORKTREE", "$REPO", "$FEATURES", "$FLOWY")


def make_roots(worktree=None, repo=None, features=None, flowy=ENGINE, home=None):
    """A list of (path, token), longest path first; a tie keeps the order worktree, repo, features, flowy, home."""
    if home is None:
        home = os.path.expanduser("~")
    roots = []
    for value, token in ((worktree, "$WORKTREE"), (repo, "$REPO"), (features, "$FEATURES"), (flowy, "$FLOWY"),
                         (home, "~")):
        if not value:
            continue
        p = os.fspath(value)
        if not os.path.isabs(p):
            continue
        p = p.rstrip("/")
        if not p:
            continue
        roots.append((p, token))
        real = os.path.realpath(p)
        if real != p and real != "/":
            roots.append((real.rstrip("/"), token))
        for top in _MAC_LINKS:  # macOS: /var is /private/var; add the alias only when it resolves to this root
            for form in (p, real):
                if form.startswith("/private" + top + "/") or form == "/private" + top:
                    alias = form[len("/private"):]
                    if os.path.realpath(alias) == real:
                        roots.append((alias, token))
    return sorted(roots, key=lambda r: -len(r[0]))


def _pattern(roots):
    return re.compile("|".join(
        r"(?<![A-Za-z0-9._~/$-])" + re.escape(p) + r"(?=/|[^A-Za-z0-9._-]|$)" for p, _ in roots))


def to_portable(text, roots):
    if not isinstance(text, str) or not roots:
        return text
    tokens = {}
    for p, t in roots:
        tokens.setdefault(p, t)
    return _pattern(roots).sub(lambda m: tokens[m.group(0)], text)


_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9._/~$-])(\$WORKTREE|\$REPO|\$FEATURES|\$FLOWY|~)(?=/|$|[^A-Za-z0-9._-])")


def from_portable(text, roots):
    if not isinstance(text, str):
        return text
    first = {}
    for p, t in roots:
        first.setdefault(t, p)
    return _TOKEN_RE.sub(lambda m: first.get(m.group(1), m.group(0)), text)


def same_command(stored, live, roots):
    s, l = str(stored).rstrip("\n"), str(live).rstrip("\n")
    if s == l:
        return True
    return to_portable(s, roots) == to_portable(l, roots)


def port_strings(value, roots):
    if isinstance(value, str):
        return to_portable(value, roots)
    if isinstance(value, dict):
        return {k: port_strings(v, roots) for k, v in value.items()}
    if isinstance(value, list):
        return [port_strings(v, roots) for v in value]
    return value


def feature_roots(fdir, state=None, task=None):
    """The roots of a feature folder (and of one task); never raises."""
    fdir = pathlib.Path(fdir)
    try:
        if state is None:
            import flowy_statefile
            state = flowy_statefile.load(fdir)
        if not isinstance(state, dict):
            state = {}
    except Exception:
        state = {}
    worktree = repo = None
    try:
        if task is not None:
            tasks = state.get("tasks")
            t = tasks.get(str(task)) if isinstance(tasks, dict) else None
            w = t.get("worktree") if isinstance(t, dict) else None
            worktree = w if isinstance(w, str) else None
        r = state.get("repo")
        repo = r if isinstance(r, str) else None
    except Exception:
        pass
    return make_roots(worktree=worktree, repo=repo, features=fdir.parent, flowy=ENGINE)


def task_roots(task_dir):
    task_dir = pathlib.Path(task_dir)
    return feature_roots(task_dir.parent.parent, task=task_dir.name)


def _port_key(d, key, roots):
    if isinstance(d, dict) and isinstance(d.get(key), str):
        d[key] = to_portable(d[key], roots)


def port_state(state, fdir):
    """Port the text fields of `state` in place; returns it."""
    if not isinstance(state, dict):
        return state
    cache = {}

    def roots(n):
        k = str(n) if isinstance(n, (str, int)) else None
        if k not in cache:
            cache[k] = feature_roots(fdir, state, k)
        return cache[k]

    tasks = state.get("tasks")
    if isinstance(tasks, dict):
        for n, t in tasks.items():
            if not isinstance(t, dict):
                continue
            r = roots(n)
            _port_key(t, "note", r)
            _port_key(t.get("run"), "refused", r)
            flow = t.get("flow")
            if isinstance(flow, dict):
                _port_key(flow, "reason", r)
                _port_key(flow.get("last"), "reason", r)
                _port_key(flow.get("before"), "reason", r)
    needs = state.get("needs")
    if isinstance(needs, list):
        for need in needs:
            if isinstance(need, dict):
                _port_key(need, "text", roots(need.get("task")))
    requests = state.get("requests")
    if isinstance(requests, list):
        for req in requests:
            if not isinstance(req, dict):
                continue
            payload = req.get("payload")
            r = roots(payload.get("task") if isinstance(payload, dict) else None)
            if isinstance(payload, dict):
                for k in ("text", "what", "title"):
                    _port_key(payload, k, r)
            for k in ("refused", "closed", "reason"):
                _port_key(req, k, r)
    return state


def _home_re(home=None):
    h = (home if home is not None else os.path.expanduser("~")).rstrip("/")
    alts = []
    if h and os.path.isabs(h):
        alts.append(re.escape(h))
    alts.append("/" + "Users" + "/[A-Za-z0-9._-]+")
    alts.append("/" + "home" + "/[A-Za-z0-9._-]+")
    alts.append("/" + "root(?=/|$)")
    return re.compile(r"(?<![A-Za-z0-9._~/$-])(?:" + "|".join(alts) + r")(?=/|[^A-Za-z0-9._-]|$)")


_PATH_END = re.compile(r"[\s\"'`<>()\[\],;]")


def home_paths(text, home=None):
    """(line number, path) of each absolute home path in `text`."""
    rx = _home_re(home)
    out = []
    for n, line in enumerate(str(text).split("\n"), 1):
        for m in rx.finditer(line):
            e = _PATH_END.search(line, m.end())
            out.append((n, line[m.start():e.start() if e else len(line)]))
    return out


def home_to_tilde(text, home=None):
    """`text` with each home prefix written as ~."""
    return _home_re(home).sub("~", text)


_LOCAL_PARTS = {".run", "inbox", "outcome", "visual", ".git"}


def is_local(rel):
    """True when the POSIX path `rel` is a local file or folder of a feature."""
    parts = [x for x in str(rel).split("/") if x]
    if not parts:
        return False
    if _LOCAL_PARTS.intersection(parts):
        return True
    if len(parts) > 2 and parts[0] == "tasks" and is_local("/".join(parts[2:])):
        return True
    r = "/".join(parts)
    if r.startswith("validate/logs/"):
        return True
    if len(parts) == 2 and parts[0] == "cost" and parts[1].endswith(".json"):
        return True
    name = parts[-1]
    return name in ("state.local.json", "flowy.local.yaml") or name.endswith((".lock", ".tmp"))
