#!/usr/bin/env python3
"""Global and workspace settings: key table, merge, validated atomic writes, `flowy config` CLI.

The global file is $XDG_CONFIG_HOME/flowy/config.yaml (default ~/.config/flowy/config.yaml); the workspace
file is <flowy home>/workspaces/<name>/flowy.yaml. Per key: workspace > global > default.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

import flowy_links  # noqa: E402

FLOWY_HOME = Path(_BIN_DIR).parent
WSROOT = FLOWY_HOME / "workspaces"

LEGACY_ENGINE = "planning.runner"
LEGACY_WARNING = "planning.runner is deprecated, use engine"
APPROVAL_NOTICE = ("global cleanup.auto: true approves automatic cleanup for every workspace "
                   "that does not set cleanup.auto: false")
_MISSING = object()
_warned = False


class ConfigError(Exception):
    """A settings file or value is unusable."""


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
    "engine": Key("enum", ("model", "tick"), "model"),
    "planning.max_parallel_tasks": Key("int", ">= 1", 2),
    "runtime": Key("enum", ("auto", "agterm", "harness"), "auto"),
    "board.stale_after": Key("duration", r"^[0-9]+[smhd]$", "30m"),
    "tick.max_fixes": Key("int", "1..10", 3),
    "tick.companion_layout": Key("enum", ("standard", "tui"), "standard"),
}
_DURATION = re.compile(r"^[0-9]+[smhd]$")


def global_path(home: Path | None = None) -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (home or Path.home()) / ".config")
    return base / "flowy" / "config.yaml"


def workspace_path(name: str) -> Path:
    return WSROOT / name / "flowy.yaml"


def workspace_names() -> list[str]:
    try:
        return sorted(p.parent.name for p in WSROOT.glob("*/flowy.yaml"))
    except OSError:
        return []


# ---- values -------------------------------------------------------------------------------------

def _allowed_text(key: str) -> str:
    spec = KEYS[key]
    if spec.type == "bool":
        return "true | false"
    if spec.type == "enum":
        return " | ".join(spec.allowed)
    if spec.type == "int":
        return "integer 1 to 10" if key == "tick.max_fixes" else "integer >= 1"
    return "a number and s, m, h or d, for example 30m"


def _unknown_key(key: str) -> ConfigError:
    return ConfigError(f"unknown key '{key}'; allowed keys: {', '.join(sorted(KEYS))}")


def _invalid(key: str, value: object, where: str = "") -> ConfigError:
    text = f"invalid {key} '{'null' if value is None else show(value)}' ({_allowed_text(key)})"
    if KEYS[key].type == "enum":
        text += f"; allowed values: {', '.join(KEYS[key].allowed)}"
    return ConfigError(text + (f" in {where}" if where else ""))


def validate(key: str, value: object, where: str = "") -> object:
    """A stored (typed) value, strictly: a quoted "true" or "3" is invalid."""
    spec = KEYS[key]
    ok = False
    if spec.type == "bool":
        ok = type(value) is bool
    elif spec.type == "enum":
        ok = isinstance(value, str) and value in spec.allowed
    elif spec.type == "int":
        ok = type(value) is int and value >= 1 and (key != "tick.max_fixes" or value <= 10)
    elif spec.type == "duration":
        ok = isinstance(value, str) and bool(_DURATION.match(value))
    if not ok:
        raise _invalid(key, value, where)
    return value


def parse_cli(key: str, text: str) -> object:
    """A CLI string as the typed value (before validate)."""
    if key not in KEYS:
        raise _unknown_key(key)
    spec = KEYS[key]
    if spec.type == "bool":
        if text not in ("true", "false"):
            raise _invalid(key, text)
        return text == "true"
    if spec.type == "int":
        if not re.fullmatch(r"[0-9]+", text):
            raise _invalid(key, text)
        return int(text)
    return text


def show(value: object) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    return str(value)


def _dig(data: dict, key: str) -> object:
    cur: object = data
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return flowy_links.load_yaml_json(path)
    except flowy_links.YamlLoadError as err:
        raise ConfigError(f"cannot read {path}: {err}") from err


def _warn_legacy() -> None:
    global _warned
    if not _warned:
        _warned = True
        print(LEGACY_WARNING, file=sys.stderr)


def _stored(key: str, data: dict, where: str) -> object:
    """The valid value of `key` in one file's data, or _MISSING (absent or null)."""
    v = _dig(data, key)
    if v is _MISSING:
        return _MISSING
    if v is None and key != "tick.companion_layout":
        return _MISSING
    return validate(key, v, where)


def effective(ws_dir: Path | None, *, keys=None, ws_config: dict | None = None) -> dict[str, tuple[object, str]]:
    keys = list(KEYS) if keys is None else list(keys)
    for k in keys:
        if k not in KEYS:
            raise _unknown_key(k)
    gpath = global_path()
    gdata = _read(gpath)
    wpath = Path(ws_dir) / "flowy.yaml" if ws_dir is not None else None
    if ws_config is not None:
        wdata = ws_config
    else:
        wdata = _read(wpath) if wpath is not None else {}
    wname = str(wpath) if wpath is not None else "workspace"
    out: dict[str, tuple[object, str]] = {}
    for key in keys:
        v = _stored(key, wdata, wname)
        if v is not _MISSING:
            out[key] = (v, "workspace")
            continue
        if key == "engine":
            legacy = _dig(wdata, LEGACY_ENGINE)
            if legacy is not _MISSING and legacy is not None:
                _warn_legacy()
                if not (isinstance(legacy, str) and legacy in KEYS["engine"].allowed):
                    raise _invalid("engine", legacy, f"{wname} (planning.runner)")
                out[key] = (legacy, "workspace (planning.runner)")
                continue
        v = _stored(key, gdata, str(gpath))
        if v is not _MISSING:
            out[key] = (v, "global")
            continue
        out[key] = (KEYS[key].default, "default")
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
        expr, msg = build(_read(path))
        if expr is None:
            return msg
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
            os.replace(tmp, path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
    return msg


def _del_expr(key: str) -> str:
    parts = key.split(".")
    expr = f"del(.{key})"
    if len(parts) > 1:
        expr += f" | del(.{'.'.join(parts[:-1])} | select(length == 0))"
    return expr


def set_value(path, key, raw, *, expect_hash=None, lock_timeout=5.0) -> str:
    if key not in KEYS:
        raise _unknown_key(key)
    value = validate(key, parse_cli(key, raw))
    expr = f".{key} = {json.dumps(value)}"
    path = Path(path)
    notice = (key == "cleanup.auto" and value is True and path.resolve() == global_path().resolve())

    def build(_data):
        return expr, (APPROVAL_NOTICE if notice else f"set {key} = {show(value)} in {path}")

    return _write(path, build, expect_hash=expect_hash, lock_timeout=lock_timeout, create_dir=True)


def unset_value(path, key, *, expect_hash=None, lock_timeout=5.0) -> str:
    if key not in KEYS:
        raise _unknown_key(key)
    path = Path(path)
    if not path.parent.exists():
        return "not set"

    def build(data):
        if _dig(data, key) is _MISSING:
            return None, "not set"
        return _del_expr(key), f"unset {key} in {path}"

    return _write(path, build, expect_hash=expect_hash, lock_timeout=lock_timeout, create_dir=False)


def _migration(data: dict, path) -> tuple[str | None, str]:
    legacy = _dig(data, LEGACY_ENGINE)
    if legacy is _MISSING or legacy is None:
        return None, ""
    if not (isinstance(legacy, str) and legacy in KEYS["engine"].allowed):
        raise _invalid("engine", legacy, f"{path} (planning.runner; left unchanged)")
    drop = f"del(.planning.runner) | del(.planning | select(length == 0))"
    if _dig(data, "engine") not in (_MISSING, None):
        return drop, "removed planning.runner (engine is set)"
    return f".engine = .planning.runner | {drop}", "migrated planning.runner to engine"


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


def _workspace_dir(name: str) -> Path:
    if not workspace_path(name).is_file():
        names = workspace_names()
        raise ConfigError(f"unknown workspace '{name}'; workspaces: {', '.join(names) if names else '(none)'}")
    return WSROOT / name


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
    if opts["global"] and opts["workspace"]:
        return _usage_error("use either --global or --workspace <name>, not both")
    try:
        if opts["global"]:
            level, ws_name = "global", None
        else:
            ws_name = opts["workspace"] or os.environ.get("FLOWY_CONFIG_WS") or os.environ.get("FLOWY_WS") or None
            if not ws_name:
                return _usage_error("run inside a flowy repo or pass --global/--workspace <name>")
            level = "workspace"
        ws_dir = _workspace_dir(ws_name) if ws_name else None
        if cmd == "list":
            return _list(ws_dir, ws_name, opts["json"])
        if cmd == "get":
            print(show(get(args[0], ws_dir)))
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
    eff = effective(ws_dir)
    if not as_json:
        for key, (value, source) in eff.items():
            print(f"{key:<32} {show(value):<12} {source}")
        return 0
    gdata = _read(global_path())
    wdata = _read(ws_dir / "flowy.yaml") if ws_dir is not None else {}

    def level(data, key):
        v = _dig(data, key)
        if v is _MISSING and key == "engine":
            v = _dig(data, LEGACY_ENGINE)
        return None if v is _MISSING else v

    keys = {}
    for key, (value, source) in eff.items():
        spec = KEYS[key]
        allowed = list(spec.allowed) if isinstance(spec.allowed, tuple) else spec.allowed
        keys[key] = {"value": value, "source": source, "global": level(gdata, key),
                     "workspace": level(wdata, key), "allowed": allowed, "default": spec.default}
    hashes = {"global": file_hash(global_path()),
              "workspace": file_hash(ws_dir / "flowy.yaml") if ws_dir is not None else ""}
    print(json.dumps({"keys": keys, "hash": hashes, "workspace": ws_name}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
