"""Trust policy for PR comments (ADR 0026): settings, task lookup, author rules and the audit log.

Stdlib only; no GitHub call and no output of its own. Error texts are safe to print.
"""
import fcntl
import json
import os
import pathlib
import re
import subprocess
import tempfile
from collections import namedtuple

import flowy_github
from flowy_launch import script_argv

Settings = namedtuple("Settings", "mode network trusted")
Place = namedtuple("Place", "workspace ws_dir feature task trust_dir")

MODES = ("report", "enforce")
SOURCE_KEYS = ("kind", "id", "author", "revision")
FIELDS = ("time", "feature", "task", "session", "role", "provider", "runtime", "action", "target", "decision",
          "rule", "enforced_by", "sources", "approval")
MARKER_RE = re.compile(r"^<!-- flowy-reply [0-9]{1,20}(,[0-9]{1,20})* -->$")
HOST_RE = re.compile(r"^(\*\.)?[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*$")
MAX_EDITS = 50
AUTHOR_HINT = "{login: <name>, id: <number>}; the id is in https://api.github.com/users/<name> (for a bot <name>[bot])"


class TrustError(Exception):
    """Invalid settings, folder or record. The text is safe to print."""


# --- settings ---------------------------------------------------------------

def _valid_id(value):
    return type(value) is int and value > 0


def problems(cfg):
    """[(setting, message)] for every value of `trust` and `review.trusted_authors` that is refused."""
    found = []
    cfg = cfg if isinstance(cfg, dict) else {}
    trust = cfg.get("trust")
    if trust is not None:
        if not isinstance(trust, dict):
            found.append(("trust", "must be a mapping with the keys mode and network"))
        else:
            extra = sorted(str(k) for k in trust if k not in ("mode", "network"))
            if extra:
                found.append(("trust", f"unknown key {', '.join(extra)}; only mode and network are allowed"))
            mode = trust.get("mode")
            if mode is not None and mode not in MODES:
                found.append(("trust.mode", "must be report or enforce"))
            network = trust.get("network")
            if network is not None and not (
                    isinstance(network, list)
                    and all(isinstance(h, str) and HOST_RE.fullmatch(h) for h in network)):
                found.append(("trust.network", "must be a list of host names such as example.com or *.example.com"))
    review = cfg.get("review")
    if review is not None:
        if not isinstance(review, dict):
            found.append(("review", "must be a mapping"))
        else:
            authors = review.get("trusted_authors")
            if authors is not None:
                ok = isinstance(authors, list) and all(
                    isinstance(a, dict) and isinstance(a.get("login"), str) and a["login"].strip()
                    and a["login"] == a["login"].strip()
                    and _valid_id(a.get("id")) for a in authors)
                if not ok:
                    found.append(("review.trusted_authors", f"must be a list of {AUTHOR_HINT}"))
    return found


def load_settings(cfg):
    found = problems(cfg)
    if found:
        raise TrustError(f"{found[0][0]}: {found[0][1]}")
    cfg = cfg if isinstance(cfg, dict) else {}
    trust = cfg.get("trust") or {}
    review = cfg.get("review") or {}
    return Settings(trust.get("mode") or "report", list(trust.get("network") or []),
                    [{"login": a["login"], "id": a["id"]} for a in review.get("trusted_authors") or []])


# --- task folder and workspace ---------------------------------------------

def locate(task_dir):
    path = pathlib.Path(task_dir)
    if not path.is_dir():
        raise TrustError(f"task folder {task_dir} does not exist")
    try:
        name = flowy_github._artifact_owner(path, "task")
    except flowy_github.GitHubError:
        name = None
    rel = ()
    if name:
        try:
            rel = path.resolve().relative_to((flowy_github._ws_dir(name) / "features").resolve()).parts
        except (ValueError, flowy_github.GitHubError):
            rel = ()
    if not name or len(rel) != 3 or rel[1] != "tasks":
        raise TrustError(f"task folder {task_dir} is not features/<feature>/tasks/<n> of a registered workspace")
    ws_dir = flowy_github._ws_dir(name)
    return Place(name, ws_dir, rel[0], rel[2], ws_dir / "trust" / rel[0])


def workspace_config(name):
    try:
        return flowy_github._load_cfg(name, flowy_github._Deadline(30))
    except flowy_github.GitHubError as err:
        raise TrustError(str(err))


# --- reply marker -----------------------------------------------------------

def answered_ids(body):
    lines = [l.strip() for l in (body or "").splitlines() if l.strip()]
    if not lines or not MARKER_RE.match(lines[-1]):
        return []
    return [int(x) for x in lines[-1].split()[2].split(",")]


def marker(ids):
    return f"<!-- flowy-reply {','.join(str(int(i)) for i in ids)} -->"


# --- the rules --------------------------------------------------------------

def _login(value):
    value = str(value).lower()
    return value[:-5] if value.endswith("[bot]") else value


def _known_id(account):
    return isinstance(account, dict) and type(account.get("id")) is int


def judge(comment, pr_owner_id, acting_id, trusted):
    """(decision, rule) of the first rule that fits. Ids are compared; None never equals None."""
    author = comment.get("author")
    known = _known_id(author)
    if known and acting_id is not None and author["id"] == acting_id and answered_ids(comment.get("body")):
        return "deny", "own-post"
    if not known:
        return "deny", "unknown-author"
    editors = comment.get("editors")
    if (comment.get("editors_complete") is not True or not isinstance(editors, list) or len(editors) > MAX_EDITS
            or any(not _known_id(e) or e["id"] != author["id"] for e in editors)):
        return "deny", "edited-by-other"
    if pr_owner_id is not None and acting_id is not None and author["id"] == pr_owner_id == acting_id:
        return "allow", "owner"
    login = _login(author.get("login") or "")
    for entry in trusted or ():
        if entry.get("id") == author["id"] and _login(entry.get("login") or "") == login:
            return "allow", "trusted-author"
    if author.get("type") != "User":
        return "deny", "unlisted-bot"
    return "deny", "unlisted-author"


# --- audit ------------------------------------------------------------------

def audit_record(**fields):
    """One audit line with exactly the documented fields; anything else is refused."""
    extra = sorted(set(fields) - set(FIELDS))
    if extra:
        raise TrustError(f"audit record: unknown field {', '.join(extra)}")
    record = {}
    for key in FIELDS:
        if key == "sources":
            record[key] = _sources(fields.get(key))
        elif key == "approval":
            record[key] = fields.get(key)
        else:
            value = fields.get(key)
            record[key] = "unknown" if value in (None, "") else value
    return record


def _sources(sources):
    out = []
    for source in sources or []:
        if not isinstance(source, dict):
            raise TrustError("audit record: a source must be a mapping")
        extra = sorted(set(source) - set(SOURCE_KEYS))
        if extra:
            raise TrustError(f"audit record: unknown source field {', '.join(map(str, extra))}")
        out.append({k: source.get(k) if source.get(k) not in (None, "") else "unknown" for k in SOURCE_KEYS})
    return out


def _private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def ensure_trust_dir(trust_dir):
    """The trust folders (0700) with `trust/.gitignore` written before anything else in there."""
    trust_dir = pathlib.Path(trust_dir)
    root = trust_dir.parent
    _private_dir(root)
    ignore = root / ".gitignore"
    if not ignore.is_file() or ignore.read_text() != "*\n":
        write_private(ignore, "*\n")
    _private_dir(trust_dir)


def write_private(path, text):
    """Write `text` to `path` through a temp file in the same folder: mode 0600, then an atomic replace."""
    path = pathlib.Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def append_audit(trust_dir, records):
    """Append the records as JSON lines: one flock and one write for the whole call."""
    records = [audit_record(**r) for r in records]
    if not records:
        return
    data = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in records).encode()
    ensure_trust_dir(trust_dir)
    fd = os.open(pathlib.Path(trust_dir) / "audit.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        size = os.fstat(fd).st_size
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
        except BaseException:
            os.ftruncate(fd, size)
            raise
    finally:
        os.close(fd)


def session_fields(workspace=None):
    """session, provider and runtime for an audit record; `unknown` when a value cannot be found."""
    session = os.environ.get("CLAUDE_CODE_SESSION_ID") or "unknown"
    runtime = "unknown"
    env = dict(os.environ)
    if workspace:
        env["FLOWY_WS"] = workspace
    try:
        res = subprocess.run([*script_argv(flowy_github.HOME / "bin" / "flowy"), "runtime"], env=env, capture_output=True,
                             text=True, stdin=subprocess.DEVNULL, timeout=30)
        if res.returncode == 0 and re.fullmatch(r"[a-z]+", res.stdout.strip()):
            runtime = res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return {"session": session, "provider": "claude" if session != "unknown" else "unknown", "runtime": runtime}
