#!/usr/bin/env python3
"""Global and workspace settings: key table, merge, validated atomic writes, `flowy config` CLI.

The global file is $XDG_CONFIG_HOME/flowy/config.yaml (default ~/.config/flowy/config.yaml); the workspace
file is <flowy home>/workspaces/<name>/flowy.yaml. Per key: workspace > global > default.
"""

from __future__ import annotations

import contextlib
import copy
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

import flowy_agents  # noqa: E402
import flowy_links  # noqa: E402

FLOWY_HOME = Path(_BIN_DIR).parent
WSROOT = FLOWY_HOME / "workspaces"

LEGACY_ENGINE = "planning.runner"
LEGACY_WARNING = "planning.runner is deprecated, use engine"
TICK_WARNING = "engine tick is removed and read as coordinator; flowy workspace update <name> rewrites it"
APPROVAL_NOTICE = ("global cleanup.auto: true approves automatic cleanup for every workspace "
                   "that does not set cleanup.auto: false")
_MISSING = object()
_warned = False
_warned_tick = False


class ConfigError(Exception):
    """A settings file or value is unusable."""


class UnknownWorkspace(ConfigError):
    """No workspace has this name."""


@dataclass(frozen=True)
class Key:
    type: str
    allowed: object
    default: object


KEYS: dict[str, Key] = {
    "cleanup.delete_worktree": Key("bool", (True, False), False),
    "cleanup.delete_local_branch": Key("bool", (True, False), False),
    "cleanup.delete_remote_branch": Key("bool", (True, False), False),
    "cleanup.auto": Key("bool", (True, False), False),
    "cleanup.interval_minutes": Key("int", ">= 1", 10),
    "coordinator.pr_poll_seconds": Key("int", ">= 30", 120),
    "coordinator.merge_task_prs": Key("bool", (True, False), False),
    "leader.required_checks": Key("list", "names", []),
    "leader.keep_awake": Key("bool", (True, False), True),
    "engine": Key("enum", ("model", "tick", "coordinator"), "coordinator"),
    "sessions.need": Key("enum", ("on", "off"), "on"),
    "sessions.need_timeout_seconds": Key("int", ">= 60", 900),
    "planning.max_parallel_tasks": Key("int", ">= 1", 2),
    "planning.approval_rounds": Key("int", ">= 1", 2),
    "limits.new_tests_per_task": Key("int", ">= 1", 12),
    "limits.slow_tests_per_task": Key("int", ">= 1", 2),
    "runtime": Key("enum", ("auto", "agterm", "harness"), "auto"),
    "board.stale_after": Key("duration", r"^[0-9]+[smhd]$", "30m"),
    "tick.max_fixes": Key("int", "1..10", 3),
    "tick.companion_layout": Key("enum", ("standard", "tui"), "standard"),
    "tick.ci": Key("bool", (True, False), True),
}
_DURATION = re.compile(r"^[0-9]+[smhd]$")


def global_path(home: Path | None = None) -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (home or Path.home()) / ".config")
    return base / "flowy" / "config.yaml"


def workspace_path(name: str) -> Path:
    return workspace_dir(name) / "flowy.yaml"


_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_registry_cache: dict = {}


def _is_pointer(entry) -> bool:
    """True for a `<name>.path` entry that is itself a regular file (a symlink is never a pointer: ADR 0071)."""
    if not (entry.name.endswith(".path") and len(entry.name) > 5):
        return False
    try:
        return stat.S_ISREG(entry.lstat().st_mode)
    except OSError:
        return False


def _safe_resolve(path) -> Path:
    try:
        return Path(path).resolve()
    except (OSError, RuntimeError, ValueError):
        return Path(os.path.abspath(str(path).replace("\0", "?")))


def pointer_text_problem(target) -> str | None:
    """Why `target` cannot be written to a `.path` file and read back unchanged, else None."""
    text = str(target)
    if not os.path.isabs(text):
        return f"{text!r} is not an absolute path"
    if text != text.strip() or any(c in text for c in "\r\n\0") or len(text.splitlines()) != 1:
        return f"{text!r} has leading or trailing blanks, a line break or a NUL, so it cannot be stored in a .path file"
    return None


def _read_pointer(entry):
    """(dir, problem) of a `<entry>.path` file: one line, `~` or an absolute path."""
    try:
        lines = entry.read_text(encoding="utf-8").strip().splitlines()
    except (OSError, UnicodeDecodeError) as err:
        return entry, f"workspace entry {entry.name!r}: cannot read {entry}: {err}"
    if len(lines) != 1 or not lines[0].strip():
        return entry, f"workspace entry {entry.name!r}: {entry} must hold exactly one line, the workspace dir"
    text = lines[0].strip()
    if "\0" in text:
        return entry, f"workspace entry {entry.name!r}: {text!r} in {entry} holds a NUL"
    try:
        target = Path(text).expanduser() if text.startswith("~") else Path(text)
    except (RuntimeError, ValueError) as err:
        return entry, f"workspace entry {entry.name!r}: cannot expand {text!r} in {entry}: {err}"
    if not target.is_absolute():
        return entry, f"workspace entry {entry.name!r}: {text!r} in {entry} is not an absolute path"
    return target, None


def _valid_name(name) -> bool:
    return isinstance(name, str) and bool(_NAME_RE.fullmatch(name)) and ".." not in name


def valid_name(name) -> bool:
    """True for a usable workspace name (the registry's rule)."""
    return _valid_name(name)


def declared_name(ypath):
    """(present, value) of `name:` in the flowy.yaml `ypath`, with its YAML type (a string; None for `null`; a number,
    ...), read as the registry reads it. ConfigError when the file cannot be read or parsed."""
    raw = _quick_name(Path(ypath))
    if raw is _COMPLEX:
        raw = _snapshot(ypath)[0].get("name", _MISSING)
    return (False, None) if raw is _MISSING else (True, raw)


def declared_repo(ypath):
    """(present, value) of the top-level `repo:` of flowy.yaml `ypath`; ConfigError when it cannot be read."""
    got = _quick_scan(Path(ypath), "repo") if Path(ypath).exists() else (_MISSING, set())
    if got is not _COMPLEX:
        return (got[0] is not _MISSING, None if got[0] is _MISSING else got[0])
    data = _snapshot(ypath)[0]
    return ("repo" in data, data.get("repo"))


LOCAL_FILE = "flowy.local.yaml"


def workspace_repo(ws, root=None, home=None):
    """The one lookup of a workspace repo (ADR 0071, 0076): `repo` of flowy.local.yaml beside flowy.yaml when set,
    else `repo` of flowy.yaml; `~` expanded, relative to the workspace dir, resolved. None when no repo is set.
    ConfigError for an unreadable local file or one with another key; no existence check, no fallback."""
    if isinstance(ws, Path) or "/" in str(ws):
        ws_dir = Path(ws)
    else:
        ws_dir = workspace_dir(str(ws), root)
    local = ws_dir / LOCAL_FILE
    source = local
    try:
        got = _quick_scan(local, "repo") if os.path.lexists(local) else (_MISSING, set())
        if got is _COMPLEX:
            data = _snapshot(local)[0]
            got = (data.get("repo"), set(data))
        for key in sorted(got[1]):
            if key != "repo":
                raise ConfigError(f"{local}: unknown key {key!r}; {LOCAL_FILE} holds only repo")
        value = None if got[0] is _MISSING else got[0]
        if value is not None and not isinstance(value, str):
            raise ConfigError(f"{local}: repo must be a path")
        if value is None or not value.strip():
            source = ws_dir / "flowy.yaml"
            value = declared_repo(source)[1]
            if not isinstance(value, str) or not value.strip():
                return None
        value = value.strip()
        if "\0" in value:
            raise ConfigError(f"{source}: repo holds a NUL character")
    except ConfigError as err:
        err.file = source
        raise
    base = Path(home) if home is not None else Path.home()
    try:
        if value == "~":
            path = base
        elif value.startswith("~/"):
            path = base / value[2:].lstrip("/")
        else:
            path = Path(value)
            if not path.is_absolute():
                path = ws_dir / path
        return path.resolve()
    except (OSError, RuntimeError, ValueError) as err:
        bad = ConfigError(f"{source}: cannot resolve repo {value!r}: {err}")
        bad.file = source
        raise bad from err


def _scan(root=None):
    """(good, problems, entries): name -> entry path; lookup key -> message; [(entry path, real dir, name|None, message|None)].

    The name of a workspace is `name:` of its flowy.yaml, else the entry name (ADR 0071). An invalid or duplicated
    name, or two entries on one dir, makes those entries unusable; nothing falls back to the entry name."""
    root = Path(root) if root is not None else WSROOT
    try:
        listing = sorted(p for p in root.iterdir() if not p.name.startswith("."))
    except OSError:
        listing = []
    found = []  # (entry, dir, entry name, pointer problem)
    for entry in listing:
        if _is_pointer(entry):
            target, problem = _read_pointer(entry)
            found.append((entry, target, entry.name[:-5], problem))
        else:
            found.append((entry, entry, entry.name, None))
    sig = [str(root)]
    for entry, where, _ename, problem in found:
        try:
            st = (where / "flowy.yaml").stat()
            sig.append((entry.name, str(_safe_resolve(where)), problem, st.st_mtime_ns, st.st_size))
        except (OSError, ValueError):
            sig.append((entry.name, str(_safe_resolve(where)), problem, None, None))
        if where is not entry:
            try:
                sig.append(entry.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                pass
    key = tuple(sig)
    if _registry_cache.get("key") == key:
        return _registry_cache["value"]
    entries = []
    for entry, where, ename, problem in found:
        ypath = where / "flowy.yaml"
        real = _safe_resolve(where)
        pointer = where is not entry
        if problem is not None:
            entries.append([entry, real, None, problem, where, ename])
            continue
        try:
            is_yaml = ypath.is_file()
        except (OSError, ValueError):
            is_yaml = False
        if not is_yaml:
            if entry.is_symlink() or pointer:
                entries.append([entry, real, None, f"workspace entry {entry.name!r}: target {real} is missing or has no flowy.yaml",
                                where, ename])
            continue
        try:
            raw = _quick_name(ypath)
            if raw is _COMPLEX:
                raw = _snapshot(ypath)[0].get("name", _MISSING)
        except ConfigError as err:
            entries.append([entry, real, None, f"workspace entry {entry.name!r}: {err}", where, ename])
            continue
        if raw is _MISSING:
            entries.append([entry, real, ename, None, where, ename])
        elif _valid_name(raw):
            entries.append([entry, real, raw, None, where, ename])
        else:
            entries.append([entry, real, None, f"workspace entry {entry.name!r}: invalid name: {raw!r} in {ypath} "
                            "(use [a-z0-9][a-z0-9._-]*)", where, ename])
    for field, label in ((2, "name"), (1, "dir")):
        groups: dict = {}
        for item in entries:
            if item[3] is None:
                groups.setdefault(item[field], []).append(item)
        for value, group in groups.items():
            if len(group) > 1:
                names = ", ".join(sorted(i[0].name for i in group))
                for item in group:
                    item[3] = f"workspace {label} {str(value)!r} is used by more than one entry: {names}"
    good = {i[2]: i[4] for i in entries if i[3] is None}
    problems = {}
    for item in entries:
        if item[3] is not None:
            problems[item[5]] = item[3]
            problems.setdefault(item[0].name, item[3])
            if item[2] is not None:
                problems[item[2]] = item[3]
    value = (good, problems, [tuple(i) for i in entries])
    _registry_cache.update(key=key, value=value)
    return value


_COMPLEX = object()
_QKEY = re.compile(r"(?P<i> *)(?P<k>[A-Za-z_][A-Za-z0-9_-]*):(?:[ ]+(?P<v>.*?))?[ ]*$")
_QPLAIN = re.compile(r"[A-Za-z0-9_/.~][^\s#:\[\]{}&*!|>%@`,?\"'\\]*(?: [^\s#:\[\]{}&*!|>%@`,?\"'\\]+)*")
_QQUOTED = re.compile(r"\"[^\"\\\n]*\"|'[^'\n]*'")
_QSPECIAL = re.compile(r"(?i)null|~|true|false|yes|no|on|off|y|n|[-+]?[0-9.][0-9._e+:-]*|[-+.]?(inf|nan)")


def _quick_name(ypath):
    got = _quick_scan(ypath, "name")
    return got if got is _COMPLEX else got[0]


def _quick_scan(ypath, wanted):
    """(value of `wanted`, set of top-level keys) read in-process, only when the whole file is a plain nested mapping that this reader can check line
    by line (so it accepts what the YAML parser accepts): the value, _MISSING when there is no such key, _COMPLEX
    when anything else is in the file and the yq parser has to decide."""
    try:
        text = ypath.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise ConfigError(f"cannot read {ypath}: {err}") from err
    if text.lstrip().startswith(("{", "[")):  # a flow mapping: JSON in-process, any other flow style by the parser
        try:
            data = json.loads(text)
        except ValueError:
            return _COMPLEX
        return (data.get(wanted, _MISSING), set(data)) if isinstance(data, dict) else _COMPLEX
    found = _MISSING
    top: set = set()
    stack = [0]
    opens = False
    first = True
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if "\t" in line or not line.isascii():
            return _COMPLEX
        if "#" in line:
            if re.search(r"[\"']", line):
                return _COMPLEX
            line = re.sub(r"[ ]+#.*$", "", line)
        m = _QKEY.fullmatch(line)
        if m is None:
            return _COMPLEX
        n, key, v = len(m.group("i")), m.group("k"), m.group("v")
        if v is not None and _QQUOTED.fullmatch(v) is None and _QPLAIN.fullmatch(v) is None:
            return _COMPLEX
        if first and n != 0:
            return _COMPLEX
        first = False
        if n > stack[-1]:
            if not opens:
                return _COMPLEX
            stack.append(n)
        elif n < stack[-1]:
            while stack[-1] > n:
                stack.pop()
            if stack[-1] != n:
                return _COMPLEX
        opens = v is None
        if n == 0:
            if key in top:
                return _COMPLEX
            top.add(key)
            if key == wanted:
                if v is None:
                    return _COMPLEX
                if v[0] in "\"'":
                    found = v[1:-1]
                elif _QSPECIAL.fullmatch(v) or (wanted == "repo" and re.match(r"[-+]?\.?[0-9]", v)) or (wanted == "name" and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9._ -]*", v)):
                    return _COMPLEX
                else:
                    found = v
    return found, top


def workspaces(root=None) -> dict:
    """name -> dir (the registry entry) of every usable workspace under `root` (default: workspaces/)."""
    return dict(_scan(root)[0])


def workspace_dir(name: str, root=None) -> Path:
    """The dir of workspace `name`; ConfigError when it is unknown, broken or duplicated."""
    good, problems, entries = _scan(root)
    if name in good:
        return good[name]
    if name in problems:
        raise ConfigError(problems[name])
    raise UnknownWorkspace(f"no workspace {name}; entries: {', '.join(i[0].name for i in entries) or 'none'}")


def registry_problems(root=None) -> list:
    """[(entry name, message)] of the entries that cannot be used: broken target, invalid or duplicated name."""
    return [(i[5], i[3]) for i in _scan(root)[2] if i[3] is not None]


def broken_entries(root=None) -> list:
    """[(entry path, real dir, message)] of the entries that cannot be used."""
    return [(i[0], i[1], i[3]) for i in _scan(root)[2] if i[3] is not None]


def owner_problem(path, root=None):
    """The message of the broken registry entry whose dir holds `path`, else None."""
    p = Path(path).resolve()
    for entry, real, message in broken_entries(root):
        if p == real or real in p.parents:
            return message
    return None


def owner_problem_name(name, root=None):
    """The message of the broken registry entry that claims workspace name `name` (or is the entry of that name)."""
    return _scan(root)[1].get(name)


def new_workspace_dir(name: str, root=None) -> Path:
    """The dir a new workspace `name` is created in; ConfigError when the name or the entry is taken."""
    base = Path(root) if root is not None else WSROOT
    if not _valid_name(name):
        raise ConfigError(f"invalid workspace name {name!r} (use [a-z0-9][a-z0-9._-]*, no '..')")
    good, problems, entries = _scan(root)
    if name in good or name in problems:
        raise ConfigError(f"workspace name {name!r} is already taken")
    target = base / name
    if target.exists() or target.is_symlink() or any(i[5] == name for i in entries):
        raise ConfigError(f"{target} exists")
    return target


def workspace_names(root=None) -> list[str]:
    return sorted(_scan(root)[0])


def workspace_name_of(ws_dir, root=None) -> str | None:
    """The registered name of workspace dir `ws_dir` (a registry entry or what it points to); None when unregistered."""
    real = Path(ws_dir).resolve()
    for entry, target, name, message, _dir, _ename in _scan(root)[2]:
        if target == real:
            if message is not None:
                raise ConfigError(message)
            return name
    return None


def name_or_folder(ws_dir, root=None) -> str:
    """The registered name of workspace dir `ws_dir`, else its folder name. Only for naming a worktree folder of an
    unregistered workspace: never for a credential, a setting or `FLOWY_WS` (those need a registered name)."""
    return workspace_name_of(ws_dir, root) or Path(ws_dir).resolve().name  # workspace-name-ok


def feature_workspace(fdir, root=None) -> tuple:
    """(name, dir) of the workspace that holds <ws>/features/<feature>.

    (None, None) for a feature dir outside every registered workspace; ConfigError when its workspace has an
    invalid or duplicated name. The name is `name:` of flowy.yaml, never the name of a link target."""
    resolved = Path(fdir).resolve()
    if resolved.parent.name != "features":  # workspace-name-ok
        return None, None
    name = workspace_name_of(resolved.parent.parent, root)  # workspace-name-ok
    if name is None:
        return None, None
    return name, workspace_dir(name, root)


def pointer_path(name: str, root=None) -> Path:
    """The `.path` registry file of workspace `name`."""
    return (Path(root) if root is not None else WSROOT) / (name + ".path")


@contextlib.contextmanager
def registry_lock(root=None):
    """Hold the registry's writer lock: checks and publication of a new entry happen under it."""
    base = Path(root) if root is not None else WSROOT
    base.mkdir(parents=True, exist_ok=True)
    with open(base / ".registry.lock", "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@contextlib.contextmanager
def settings_lock(settings):
    """Hold the writer lock of the Claude settings file `settings` (lock file next to it). Not re-entrant."""
    base = Path(settings).parent
    base.mkdir(parents=True, exist_ok=True)
    with open(base / ".flowy-settings.lock", "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def write_pointer(name: str, target, root=None) -> Path:
    """Write the `.path` entry of `name` atomically and never over an existing entry (the one writer:
    `flowy workspace add --path`; call it under registry_lock together with the checks)."""
    problem = pointer_text_problem(target)
    if problem:
        raise ConfigError(problem)
    pointer = pointer_path(name, root)
    pointer.parent.mkdir(parents=True, exist_ok=True)
    tmp = pointer.with_name(f".{pointer.name}.tmp{os.getpid()}")
    tmp.write_text(f"{target}\n", encoding="utf-8")
    try:
        os.link(tmp, pointer)  # fails when the entry exists: never clobbers
    except FileExistsError:
        raise ConfigError(f"{pointer} exists") from None
    finally:
        tmp.unlink()
    return pointer


def worktree_parent(ws_dir, root=None) -> Path:
    """The `.worktrees` folder of workspace dir `ws_dir`: `workspaces/.worktrees` for a workspace registered by a
    `.path` entry, else next to the dir (a symlinked workspace: next to its target)."""
    real = _safe_resolve(ws_dir)
    base = Path(root) if root is not None else WSROOT
    for entry, target, _name, _message, _dir, _ename in _scan(root)[2]:
        if target == real and _is_pointer(entry):
            return base / ".worktrees"
    return Path(ws_dir).parent / ".worktrees"


def worktree_parents(ws_dir, root=None) -> list:
    """[current parent, ...older ones]: a workspace moved from a symlink to a `.path` entry keeps the worktrees
    that already sit next to its target."""
    parents = [worktree_parent(ws_dir, root)]
    legacy = _safe_resolve(ws_dir).parent / ".worktrees"
    if legacy not in [p.resolve() for p in parents]:
        parents.append(legacy)
    return parents


def registry_main(argv) -> int:
    """CLI for bash: `dir <name>`, `names`, `list` (name<TAB>dir)."""
    args = list(argv)
    try:
        if len(args) == 2 and args[0] == "dir":
            print(workspace_dir(args[1]))
        elif args == ["names"]:
            print("\n".join(workspace_names()))
        elif args == ["list"]:
            for name, path in sorted(workspaces().items()):
                print(f"{name}\t{path}")
            for entry, message in registry_problems():
                print(f"{entry}\t\tbroken: {message}")
        elif len(args) == 2 and args[0] == "repo":
            print(workspace_repo(args[1]) or "")
        elif args == ["repos"]:
            for name in sorted(workspaces()):
                try:
                    print(f"{name}\t{workspace_repo(name) or ''}")
                except ConfigError as err:
                    sys.stderr.write(f"flowy: {err}\n")
        else:
            sys.stderr.write("usage: flowy_config.py registry dir <name> | repo <name> | repos | names | list\n")
            return 2
    except ConfigError as err:
        sys.stderr.write(f"flowy: {err}\n")
        return 1
    return 0


BUDGET_PREFIX = "sessions.budget_usd."
_BUDGET_KEY = Key("float", "> 0", None)


def spec_for(key: str) -> Key:
    """The KEYS entry of `key`, or the key of the `sessions.budget_usd.<role>` family; KeyError otherwise."""
    if key in KEYS:
        return KEYS[key]
    role = key[len(BUDGET_PREFIX):] if key.startswith(BUDGET_PREFIX) else ""
    if role and "." not in role:
        return _BUDGET_KEY
    raise KeyError(key)


# ---- values -------------------------------------------------------------------------------------

def _allowed_text(key: str) -> str:
    spec = spec_for(key)
    if spec.type == "float":
        return "a number > 0 for a role of flowy_agents"
    if spec.type == "bool":
        return "true | false"
    if spec.type == "list":
        return "a list of check names, for example ci, lint"
    if spec.type == "enum":
        return " | ".join(spec.allowed)
    if spec.type == "int":
        if key == "coordinator.pr_poll_seconds":
            return "integer >= 30"
        if key == "sessions.need_timeout_seconds":
            return "integer 60 to 86400"
        return "integer 1 to 10" if key == "tick.max_fixes" else "integer >= 1"
    return "a number and s, m, h or d, for example 30m"


def _unknown_key(key: str) -> ConfigError:
    return ConfigError(f"unknown key '{key}'; allowed keys: {', '.join(sorted(KEYS))}")


def _invalid(key: str, value: object, where: str = "") -> ConfigError:
    text = f"invalid {key} '{'null' if value is None else show(value)}' ({_allowed_text(key)})"
    if spec_for(key).type == "enum":
        text += f"; allowed values: {', '.join(spec_for(key).allowed)}"
    return ConfigError(text + (f" in {where}" if where else ""))


def validate(key: str, value: object, where: str = "") -> object:
    """A stored (typed) value, strictly: a quoted "true" or "3" is invalid."""
    spec = spec_for(key)
    ok = False
    if spec.type == "float":
        ok = (type(value) in (int, float) and value > 0 and key[len(BUDGET_PREFIX):] in flowy_agents.DEFAULT_AGENTS)
    elif spec.type == "bool":
        ok = type(value) is bool
    elif spec.type == "list":
        ok = (type(value) is list and all(isinstance(i, str) and i.strip() and i == i.strip() for i in value)
              and len(set(value)) == len(value))
    elif spec.type == "enum":
        ok = isinstance(value, str) and value in spec.allowed
    elif spec.type == "int":
        ok = type(value) is int and value >= {"coordinator.pr_poll_seconds": 30, "sessions.need_timeout_seconds": 60}.get(key, 1) and (key != "tick.max_fixes" or value <= 10) and (key != "sessions.need_timeout_seconds" or value <= 86400)
    elif spec.type == "duration":
        ok = isinstance(value, str) and bool(_DURATION.match(value))
    if not ok:
        raise _invalid(key, value, where)
    return value


def parse_cli(key: str, text: str) -> object:
    """A CLI string as the typed value (before validate)."""
    try:
        spec = spec_for(key)
    except KeyError:
        raise _unknown_key(key) from None
    if spec.type == "float":
        try:
            number = float(text) if re.fullmatch(r"[0-9]+(\.[0-9]+)?", text) else None
        except ValueError:
            number = None
        if number is None:
            raise _invalid(key, text)
        return number
    if spec.type == "bool":
        if text not in ("true", "false"):
            raise _invalid(key, text)
        return text == "true"
    if spec.type == "int":
        if not re.fullmatch(r"[0-9]+", text):
            raise _invalid(key, text)
        return int(text)
    if spec.type == "list":
        if text.strip() == "[]":
            return []
        return [p.strip() for p in text.split(",") if p.strip()]
    return text


def show(value: object) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, list):
        return ", ".join(str(i) for i in value) if value else "[]"
    return str(value)


def _dig(data: dict, key: str) -> object:
    cur: object = data
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


def _snapshot(path) -> tuple[dict, str]:
    """(data, sha256) of one read of the file's bytes, so the values and the hash always match."""
    path = Path(path)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}, ""
    except OSError as err:
        raise ConfigError(f"cannot read {path}: {err}") from err
    return _parse_bytes(raw, path), hashlib.sha256(raw).hexdigest()


def _parse_bytes(raw: bytes, path) -> dict:
    if not raw.strip():
        return {}
    try:
        proc = subprocess.run(["yq", "-o=json", "."], input=raw, capture_output=True)
    except OSError as err:
        raise ConfigError(f"cannot read {path}: {err}") from err
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        raise ConfigError(f"cannot read {path}: failed to parse {path}: {detail}")
    try:
        data = json.loads(proc.stdout or b"{}")
    except ValueError as err:
        raise ConfigError(f"cannot read {path}: invalid JSON from yq: {err}") from err
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"cannot read {path}: expected mapping, got {type(data).__name__}")
    return data


def _read(path: Path) -> dict:
    return _snapshot(path)[0]


def _warn_legacy() -> None:
    global _warned
    if not _warned:
        _warned = True
        print(LEGACY_WARNING, file=sys.stderr)


def _warn_tick() -> None:
    global _warned_tick
    if not _warned_tick:
        _warned_tick = True
        print(TICK_WARNING, file=sys.stderr)


def _engine_value(value):
    """The stored engine as read: `tick` is read as `coordinator` (with one warning)."""
    if value == "tick":
        _warn_tick()
        return "coordinator"
    return value


_REVIEWER_BUDGET_FALLBACK = (BUDGET_PREFIX + "code_reviewer", BUDGET_PREFIX + "verifier")


def _stored_or_reviewer(key: str, data: dict, where: str) -> object:
    """_stored, and for the code_reviewer and verifier caps the same file's `reviewer` cap when the key is missing."""
    v = _stored(key, data, where)
    if v is _MISSING and key in _REVIEWER_BUDGET_FALLBACK:
        v = _stored(BUDGET_PREFIX + "reviewer", data, where)
    return v


def _stored(key: str, data: dict, where: str) -> object:
    """The valid value of `key` in one file's data, or _MISSING (absent or null)."""
    v = _dig(data, key)
    if v is _MISSING:
        return _MISSING
    if v is None and key != "tick.companion_layout":
        return _MISSING
    return validate(key, v, where)


def effective(ws_dir: Path | None, *, keys=None, ws_config: dict | None = None,
              global_config: dict | None = None) -> dict[str, tuple[object, str]]:
    keys = list(KEYS) if keys is None else list(keys)
    for k in keys:
        _known(k)
    gpath = global_path()
    gdata = global_config if global_config is not None else _read(gpath)
    wpath = Path(ws_dir) / "flowy.yaml" if ws_dir is not None else None
    if ws_config is not None:
        wdata = ws_config
    else:
        wdata = _read(wpath) if wpath is not None else {}
    wname = str(wpath) if wpath is not None else "workspace"
    out: dict[str, tuple[object, str]] = {}
    for key in keys:
        v = _stored_or_reviewer(key, wdata, wname)
        if v is not _MISSING:
            out[key] = (_engine_value(v) if key == "engine" else v, "workspace")
            continue
        if key == "engine":
            legacy = _dig(wdata, LEGACY_ENGINE)
            if legacy is not _MISSING and legacy is not None:
                if not (isinstance(legacy, str) and legacy in KEYS["engine"].allowed):
                    _warn_legacy()
                    raise _invalid("engine", legacy, f"{wname} (planning.runner)")
                if legacy != "tick":
                    _warn_legacy()
                out[key] = (_engine_value(legacy), "workspace (planning.runner)")
                continue
        v = _stored_or_reviewer(key, gdata, str(gpath))
        if v is not _MISSING:
            out[key] = (_engine_value(v) if key == "engine" else v, "global")
            continue
        if key == "engine":
            legacy = _dig(gdata, LEGACY_ENGINE)
            if legacy is not _MISSING and legacy is not None:
                if not (isinstance(legacy, str) and legacy in KEYS["engine"].allowed):
                    _warn_legacy()
                    raise _invalid("engine", legacy, f"{gpath} (planning.runner)")
                if legacy != "tick":
                    _warn_legacy()
                out[key] = (_engine_value(legacy), "global (planning.runner)")
                continue
        out[key] = (copy.copy(spec_for(key).default), "default")
    return out


def get(key, ws_dir, *, ws_config=None) -> object:
    return effective(ws_dir, keys=[key], ws_config=ws_config)[key][0]


def file_hash(path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except FileNotFoundError:
        return ""


# ---- writes -------------------------------------------------------------------------------------

@contextlib.contextmanager
def _locked(path: Path, timeout: float, create_dir: bool):
    if create_dir:
        path.parent.mkdir(parents=True, exist_ok=True)
    lock = Path(str(path) + ".lock")
    try:
        fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as err:
        raise ConfigError(f"cannot lock {path}: {err}") from err
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if time.monotonic() >= deadline:
                os.close(fd)
                raise ConfigError(f"cannot lock {path}: another process is writing it (waited {timeout:g}s)")
            time.sleep(0.05)
    try:
        yield
    finally:
        os.close(fd)  # closing releases the flock; a dead holder's lock is free


def _write(path, build, *, expect_hash, lock_timeout, create_dir) -> str:
    """Under the lock: check the hash, let build(data) -> (yq expression | None, message), apply the
    expression to a temp copy in the same folder, rename it over the file."""
    path = Path(path)
    with _locked(path, lock_timeout, create_dir):
        if expect_hash is not None and file_hash(path) != expect_hash:
            raise ConfigError(f"{path} changed since read; reload and retry")
        before = _read(path)
        expr, msg, mutate = build(before)
        if expr is None:
            return msg
        expected = copy.deepcopy(before)
        mutate(expected)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                if path.exists():
                    f.write(path.read_bytes())
            if path.exists():
                shutil.copymode(path, tmp)
            proc = subprocess.run(["yq", "-i", expr, tmp], capture_output=True, text=True)
            if proc.returncode != 0:
                raise ConfigError(f"cannot write {path}: {(proc.stderr or '').strip()}")
            try:
                got = _parse_bytes(Path(tmp).read_bytes(), path)
            except ConfigError as err:
                raise ConfigError(f"refusing to write {path}: the edit would make it unreadable "
                                  f"(YAML anchors or aliases?): {err}") from err
            if _canon(got) != _canon(expected):
                raise ConfigError(f"refusing to write {path}: the edit would change more than the named key "
                                  "(YAML anchors or aliases, or a non-mapping parent?)")
            os.replace(tmp, path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
    return msg


def _canon(data) -> str:
    return json.dumps(data, sort_keys=True)


def _py_set(data: dict, key: str, value) -> None:
    parts = key.split(".")
    cur = data
    for part in parts[:-1]:
        if not isinstance(cur.get(part), dict):
            cur[part] = {}
        cur = cur[part]
    cur[parts[-1]] = value


def _py_del(data: dict, key: str) -> None:
    parts = key.split(".")
    parent = data
    for part in parts[:-1]:
        parent = parent.get(part)
        if not isinstance(parent, dict):
            return
    parent.pop(parts[-1], None)
    if len(parts) > 1 and not parent:
        outer = data
        for part in parts[:-2]:
            outer = outer[part]
        outer.pop(parts[-2], None)


def _del_expr(key: str) -> str:
    parts = key.split(".")
    expr = f"del(.{key})"
    if len(parts) > 1:
        expr += f" | del(.{'.'.join(parts[:-1])} | select(length == 0))"
    return expr


def _known(key: str) -> None:
    try:
        spec_for(key)
    except KeyError:
        raise _unknown_key(key) from None
    if key.startswith(BUDGET_PREFIX) and key[len(BUDGET_PREFIX):] not in flowy_agents.DEFAULT_AGENTS:
        raise _invalid(key, None)


def set_value(path, key, raw, *, expect_hash=None, lock_timeout=5.0) -> str:
    _known(key)
    value = validate(key, parse_cli(key, raw))
    expr = f".{key} = {json.dumps(value, ensure_ascii=False)}"
    path = Path(path)
    notice = (key == "cleanup.auto" and value is True and path.resolve() == global_path().resolve())

    def build(data):
        parent = _dig(data, key.rsplit(".", 1)[0]) if "." in key else None
        if parent is not _MISSING and parent is not None and not isinstance(parent, dict):
            raise ConfigError(f"cannot set {key} in {path}: {key.rsplit('.', 1)[0]} is not a mapping there")
        return (expr, (APPROVAL_NOTICE if notice else f"set {key} = {show(value)} in {path}"),
                lambda d: _py_set(d, key, value))

    return _write(path, build, expect_hash=expect_hash, lock_timeout=lock_timeout, create_dir=True)


def unset_value(path, key, *, expect_hash=None, lock_timeout=5.0) -> str:
    _known(key)
    path = Path(path)

    def build(data):
        if _dig(data, key) is _MISSING:
            hint = "not set"
            if key == "engine" and _dig(data, LEGACY_ENGINE) not in (_MISSING, None):
                hint = "not set (the engine value comes from planning.runner; flowy workspace update migrates it)"
            if not path.exists():
                return ".", hint, lambda d: None  # create the empty file (global settings)
            return None, hint, None
        return _del_expr(key), f"unset {key} in {path}", lambda d: _py_del(d, key)

    return _write(path, build, expect_hash=expect_hash, lock_timeout=lock_timeout, create_dir=True)


def _migration(data: dict, path):
    legacy = _dig(data, LEGACY_ENGINE)
    has_legacy = legacy is not _MISSING and legacy is not None
    if has_legacy and not (isinstance(legacy, str) and legacy in KEYS["engine"].allowed):
        raise _invalid("engine", legacy, f"{path} (planning.runner; left unchanged)")
    current = _dig(data, "engine")
    has_engine = current not in (_MISSING, None)
    tick = current == "tick" if has_engine else (has_legacy and legacy == "tick")
    if not has_legacy and not tick:
        return None, "", None
    drop = "del(.planning.runner) | del(.planning | select(length == 0))"

    def mutate(d):
        if tick:
            d["engine"] = "coordinator"
        elif not has_engine:
            d["engine"] = legacy
        if has_legacy:
            _py_del(d, LEGACY_ENGINE)

    if tick:
        expr = '.engine = "coordinator"' + (f" | {drop}" if has_legacy else "")
        note = "rewrote engine tick as coordinator" if has_engine else "migrated planning.runner to engine"
        return expr, note, mutate
    if has_engine:
        return drop, "removed planning.runner (engine is set)", mutate
    return f".engine = .planning.runner | {drop}", "migrated planning.runner to engine", mutate


def migrate_engine(path, *, dry_run=False) -> str:
    path = Path(path)
    if dry_run:
        return _migration(_read(path), path)[1]
    if not path.exists():
        return ""
    return _write(path, lambda data: _migration(data, path), expect_hash=None, lock_timeout=5.0, create_dir=False)


# ---- CLI ----------------------------------------------------------------------------------------

def _usage_error(msg: str) -> int:
    print(f"flowy config: {msg}", file=sys.stderr)
    return 2


USAGE = ("usage: flowy config list [--json] | get <key> | set <key> <value> | unset <key> "
         "[--global | --workspace <name>] [--expect-hash <hex>]")


def _parse(argv):
    opts = {"global": False, "workspace": None, "json": False, "expect_hash": None}
    pos = []
    it = iter(argv)
    for a in it:
        if a == "--global":
            opts["global"] = True
        elif a == "--json":
            opts["json"] = True
        elif a in ("--workspace", "--expect-hash"):
            v = next(it, None)
            if v is None:
                raise ValueError(f"{a} needs a value")
            opts[a[2:].replace("-", "_")] = v
        elif a.startswith("--workspace=") or a.startswith("--expect-hash="):
            name, _, v = a[2:].partition("=")
            opts[name.replace("-", "_")] = v
        elif a.startswith("--"):
            raise ValueError(f"unknown flag {a}")
        else:
            pos.append(a)
    return pos, opts


def main(argv) -> int:
    try:
        pos, opts = _parse(list(argv))
    except ValueError as err:
        return _usage_error(f"{err}\n{USAGE}")
    if not pos or pos[0] not in ("list", "get", "set", "unset"):
        return _usage_error(USAGE)
    cmd, args = pos[0], pos[1:]
    want = {"list": 0, "get": 1, "set": 2, "unset": 1}[cmd]
    if len(args) != want:
        return _usage_error(USAGE)
    if opts["global"] and opts["workspace"] is not None:
        return _usage_error("use either --global or --workspace <name>, not both")
    try:
        if opts["global"]:
            level, ws_name = "global", None
        else:
            if opts["workspace"] is not None:
                ws_name = opts["workspace"]
                if not ws_name:
                    return _usage_error("--workspace needs a workspace name")
            else:
                ws_name = os.environ.get("FLOWY_CONFIG_WS") or os.environ.get("FLOWY_WS") or None
            if not ws_name:
                return _usage_error("run inside a flowy repo or pass --global/--workspace <name>")
            level = "workspace"
        ws_dir = workspace_dir(ws_name) if ws_name else None
        if cmd == "list":
            return _list(ws_dir, ws_name, opts["json"])
        if cmd == "get":
            value = get(args[0], ws_dir)
            print("" if value is None else show(value))  # an unset key without a default prints nothing
            return 0
        path = global_path() if level == "global" else workspace_path(ws_name)
        if cmd == "set":
            print(set_value(path, args[0], args[1], expect_hash=opts["expect_hash"]))
        else:
            print(unset_value(path, args[0], expect_hash=opts["expect_hash"]))
        return 0
    except ConfigError as err:
        print(f"flowy config: {err}", file=sys.stderr)
        return 1


def _list(ws_dir, ws_name, as_json: bool) -> int:
    gpath = global_path()
    gdata, ghash = _snapshot(gpath)
    wdata, whash = _snapshot(ws_dir / "flowy.yaml") if ws_dir is not None else ({}, "")
    # the budget keys that are set in either file are listed too
    keys = list(KEYS)
    for data in (wdata, gdata):
        budgets = _dig(data, BUDGET_PREFIX.rstrip("."))
        for role in (budgets if isinstance(budgets, dict) else {}):
            key = BUDGET_PREFIX + str(role)
            if key not in keys and role in flowy_agents.DEFAULT_AGENTS:
                keys.append(key)
    eff = effective(ws_dir, keys=keys, ws_config=wdata, global_config=gdata)
    if not as_json:
        for key, (value, source) in eff.items():
            print(f"{key:<32} {show(value):<12} {source}")
        return 0

    def level(data, key, workspace):
        v = _dig(data, key)
        if workspace and key == "engine" and v in (_MISSING, None):
            v = _dig(data, LEGACY_ENGINE)
        return None if v is _MISSING else v

    keys = {}
    for key, (value, source) in eff.items():
        spec = spec_for(key)
        allowed = list(spec.allowed) if isinstance(spec.allowed, tuple) else spec.allowed
        keys[key] = {"value": value, "source": source, "global": level(gdata, key, False),
                     "workspace": level(wdata, key, True), "allowed": allowed, "default": copy.copy(spec.default)}
    print(json.dumps({"keys": keys, "hash": {"global": ghash, "workspace": whash}, "workspace": ws_name}, indent=2))
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["registry"]:
        sys.exit(registry_main(sys.argv[2:]))
    sys.exit(main(sys.argv[1:]))
