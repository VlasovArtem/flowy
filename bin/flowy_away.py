#!/usr/bin/env python3
"""flowy away: the developer's time- and budget-limited grant (ADR 0073).

The grant lives in ~/.config/flowy/away.json. Every check tests the expiry itself; `sweep` only cleans up.
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import json
import math
import os
import pathlib
import re
import subprocess
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flowy_config  # noqa: E402
import flowy_cost_readers  # noqa: E402

FIELDS = ("id", "created", "expires", "workspace", "scopes", "budget_usd", "cost_baseline", "leader",
          "rules_added", "approvals")
SCOPES = ("approve-plans", "merge")
MAX_HOURS = 72
MERGE_NOTE = "note: nothing uses the merge grant yet (#873)"


def _now():
    return dt.datetime.now(dt.timezone.utc)


def _parse(s):
    t = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def _iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def grant_path() -> pathlib.Path:
    return pathlib.Path.home() / ".config" / "flowy" / "away.json"


def load_raw():
    """The grant dict as stored (cleanup reads it to remove rules), or None when absent, unreadable, not an object
    or lacks a contract field. Not validated: use load_grant for decisions."""
    try:
        g = json.loads(grant_path().read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(g, dict) or any(f not in g for f in FIELDS):
        return None
    return g


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _valid(g):
    sc = g["scopes"]
    return (isinstance(sc, list) and bool(sc) and all(isinstance(x, str) and x in SCOPES for x in sc)
            and _num(g["budget_usd"]) and g["budget_usd"] > 0 and _num(g["cost_baseline"])
            and isinstance(g["workspace"], str) and bool(g["workspace"])
            and isinstance(g["created"], str) and isinstance(g["expires"], str)
            and isinstance(g["rules_added"], list) and isinstance(g["approvals"], list)
            and (g["leader"] is None or isinstance(g["leader"], str)))


def load_grant():
    """The valid grant dict, or None when the file is absent, unreadable, malformed or has a bad field."""
    g = load_raw()
    return g if g is not None and _valid(g) else None


def save_grant(g):
    p = grant_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(g, indent=2) + "\n")
    os.replace(tmp, p)


def _expired(g, now):
    try:
        return now >= _parse(g["expires"])
    except (ValueError, TypeError):
        return True


def active_grant(now=None):
    g = load_grant()
    if g is None or _expired(g, now or _now()):
        return None
    return g


@contextlib.contextmanager
def grant_lock():
    p = grant_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_name(p.name + ".lock"), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def update_grant(fn):
    """Apply fn to the active grant under the lock and save it; None (nothing written) when it is gone or expired."""
    with grant_lock():
        g = active_grant()
        if g is None:
            return None
        g2 = fn(g)
        save_grant(g2)
        return g2


class CostReadError(Exception):
    """The cost snapshots could not be read consistently."""


def _snapshots_locked(cdir):
    """Snapshots of one cost folder, read under the lock record() takes there (shared: recorders wait)."""
    try:
        fd = os.open(cdir, os.O_RDONLY)
    except OSError as e:
        raise CostReadError(str(e))
    try:
        for _ in range(100):
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise CostReadError(f"cost folder busy: {cdir}")
        out = []
        for p in sorted(pathlib.Path(cdir).glob("*.json")):
            try:
                x = json.loads(p.read_text())
            except FileNotFoundError:
                continue  # removed while we hold the lock: not a recorder's replace
            except (OSError, ValueError):
                continue  # corrupt: counts 0
            if isinstance(x, dict) and isinstance(x.get("step", ""), str) \
                    and isinstance(x.get("session_id"), str) and isinstance(x.get("models"), dict):
                out.append(x)
        return out
    finally:
        os.close(fd)


def recorded_cost(ws_dir) -> float:
    """Sum of models[*].usd over the cost snapshots; raises CostReadError when a folder cannot be read safely."""
    total = 0.0
    root = pathlib.Path(ws_dir) / "features"
    for cdir in sorted(root.glob("**/cost")):
        if not cdir.is_dir():
            continue
        for s in _snapshots_locked(cdir):
            for m in s["models"].values():
                u = m.get("usd") if isinstance(m, dict) else None
                if _num(u):
                    total += u
    return total


def budget_spent(g) -> float:
    return round(max(0.0, recorded_cost(g["workspace"]) - g["cost_baseline"]), 4)


def check(scope, workspace_dir=None, now=None):
    """(ok, reason). Fails closed."""
    g = active_grant(now)
    if g is None:
        return False, "no active away grant"
    if scope not in (g.get("scopes") or []):
        return False, f"the grant does not name {scope}"
    try:
        spent, budget = budget_spent(g), float(g["budget_usd"])
    except (TypeError, ValueError, OSError, CostReadError):
        return False, "the grant budget is unreadable"
    if not spent < budget:
        return False, f"the budget is spent ({spent:g} of {budget:g} USD)"
    if workspace_dir is not None and os.path.realpath(workspace_dir) != g["workspace"]:
        return False, "the grant belongs to another workspace"
    return True, "ok"


def settings_path() -> pathlib.Path:
    return pathlib.Path.home() / ".claude" / "settings.json"


def flowy_home() -> pathlib.Path:
    return pathlib.Path(os.path.dirname(os.path.abspath(__file__))).parent


def rules_for(g) -> list:
    return []


def apply_rules(g):
    return None


def remove_rules(g):
    return None


def _sweep_locked(now=None):
    g = load_raw()
    if g is not None and _expired(g, now or _now()):
        remove_rules(g)
        grant_path().unlink(missing_ok=True)


def sweep(now=None):
    with grant_lock():
        _sweep_locked(now)


def _err(msg):
    print(f"flowy away: {msg}", file=sys.stderr)
    return 1


def _duration(s):
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([mhd])", s or "")
    if not m:
        return None
    hours = float(m.group(1)) * {"m": 1 / 60, "h": 1, "d": 24}[m.group(2)]
    return dt.timedelta(hours=hours) if 0 < hours <= MAX_HOURS else None


def _budget(s):
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v > 0 else None


def _status_lines(g):
    try:
        spent = budget_spent(g)
        budget = float(g["budget_usd"])
        spent_txt = f"spent {spent:g} USD, left {max(0.0, budget - spent):g} USD of {budget:g}"
    except (TypeError, ValueError, OSError, KeyError, CostReadError) as e:
        spent_txt = f"unreadable ({e}); treated as spent"
    lines = [f"away: on", f"scopes: {', '.join(g['scopes'])}", f"expires: {g['expires']}",
             f"budget: {spent_txt}"]
    if "merge" in g["scopes"]:
        lines.append(MERGE_NOTE)
    return lines


def cmd_on(a):
    delta = _duration(a.duration)
    if delta is None:
        return _err(f"--for must be a number plus m, h or d, above 0 and at most {MAX_HOURS}h (got {a.duration!r})")
    budget = _budget(a.budget)
    if budget is None:
        return _err(f"--budget must be a positive number of USD (got {a.budget!r})")
    scopes = [s for s, on in (("approve-plans", a.approve_plans), ("merge", a.merge)) if on]
    if not scopes:
        return _err("name at least one scope: --approve-plans or --merge")
    if not sys.stdin.isatty():
        return _err("needs the developer at a terminal (stdin is not one)")
    for var in sorted(os.environ):
        if var in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "FLOWY_TASK_DIR") or var.startswith("CODEX_"):
            return _err(f"refused inside an agent session ({var} is set)")
    sweep()
    if grant_path().exists():
        return _err("a grant is already there: run `flowy away off` first" if load_grant() is not None
                    else f"{grant_path()} exists but is unreadable: run `flowy away off` first")
    name = os.environ.get("FLOWY_CONFIG_WS", "")
    if not name:
        return _err("no workspace here (run it inside a flowy workspace repo)")
    try:
        ws = os.path.realpath(flowy_config.workspace_dir(name))
    except flowy_config.ConfigError as e:
        return _err(str(e))
    now = _now().replace(microsecond=0)
    try:
        baseline = recorded_cost(ws)
    except CostReadError as e:
        return _err(f"cannot read the recorded cost consistently: {e}")
    g = {"id": uuid.uuid4().hex, "created": _iso(now), "expires": _iso(now + delta), "workspace": ws,
         "scopes": scopes, "budget_usd": budget, "cost_baseline": baseline, "leader": a.leader,
         "rules_added": [], "approvals": []}
    print(f"workspace: {ws}\nscopes: {', '.join(scopes)}\nexpires: {g['expires']}\nbudget: {budget:g} USD")
    if "merge" in scopes:
        print(MERGE_NOTE)
    for r in rules_for(g):
        print(f"permission rule: {r}")
    try:
        typed = input("Type yes to start: ")
    except (EOFError, KeyboardInterrupt):
        typed = None
    if typed != "yes":
        return _err("not confirmed; nothing changed")
    with grant_lock():
        _sweep_locked()
        if grant_path().exists():
            return _err("a grant appeared meanwhile: run `flowy away off` first")
        if _now() >= _parse(g["expires"]):
            return _err("the grant would already be expired; use a longer --for")
        save_grant(g)
        apply_rules(g)
    print("away: on")
    return 0


def cmd_off(a):
    with grant_lock():
        p = grant_path()
        if not p.exists():
            print("away: off")
            return 0
        g = load_raw()
        if g is None:
            print("flowy away: the grant file was unreadable; rules it added may remain in ~/.claude/settings.json",
                  file=sys.stderr)
        else:
            remove_rules(g)
        p.unlink(missing_ok=True)
    print("away: off")
    return 0


def cmd_status(a):
    g = active_grant()
    if g:
        print("\n".join(_status_lines(g)))
    elif grant_path().exists():
        print("away: the grant file is unreadable or invalid (nothing is approved); run `flowy away off`")
    else:
        print("away: off")
    return 0


def cmd_check(a):
    ok, why = check(a.scope)
    if ok:
        return 0
    return _err(why)


def cmd_state(a):
    """`approve` / `reject`: flowy-state does every check."""
    state = os.path.join(os.path.dirname(os.path.abspath(__file__)), "flowy-state")
    feature = os.path.abspath(os.path.expanduser(a.feature))
    if not os.path.isdir(feature):  # a name would let the feature argument change which command runs
        return _err(f"{a.cmd}: the feature must be an existing folder: {a.feature}")
    return subprocess.run([sys.executable, state, feature, a.cmd, *a.rest]).returncode


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="flowy away", description="developer-started, time- and budget-limited grant")
    sub = ap.add_subparsers(dest="cmd", required=True)
    on = sub.add_parser("on", help="start a grant (needs a terminal)")
    on.add_argument("--for", dest="duration", required=True, help="duration, e.g. 8h (max 72h)")
    on.add_argument("--budget", required=True, help="USD the run may spend")
    on.add_argument("--approve-plans", action="store_true")
    on.add_argument("--merge", action="store_true")
    on.add_argument("--leader", default=None, help="session id of the leader session")
    on.set_defaults(fn=cmd_on)
    sub.add_parser("off", help="end the grant").set_defaults(fn=cmd_off)
    sub.add_parser("status", help="show the grant").set_defaults(fn=cmd_status)
    ck = sub.add_parser("check", help="exit 0 when the scope is granted")
    ck.add_argument("scope", choices=SCOPES)
    ck.set_defaults(fn=cmd_check)
    for name in ("approve", "reject"):
        p = sub.add_parser(name, help=f"flowy-state <feature> {name} ...")
        p.add_argument("feature")
        p.add_argument("rest", nargs=argparse.REMAINDER)
        p.set_defaults(fn=cmd_state)
    a = ap.parse_args(argv)
    if a.cmd != "on":
        sweep()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
