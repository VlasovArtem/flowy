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
import flowy_statefile  # noqa: E402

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
    """The narrow allow rules a grant adds: only `flowy away approve|reject|review` (ADR 0073)."""
    if "approve-plans" not in (g.get("scopes") or []):
        return []
    home = flowy_home()
    forms = []
    try:
        forms.append("~/" + str(home.relative_to(pathlib.Path.home())))
    except ValueError:
        pass
    forms.append(str(home))
    return [f"Bash({f}/bin/flowy away {cmd}:*)" for f in forms for cmd in ("approve", "reject", "review")]


def _edit_settings(change, record=None):
    """Read settings.json, apply change(data) to the parsed object, call record(data) and write it back with a re-read
    just before the replace (another writer's change makes a retry). The caller holds the settings lock."""
    path = pathlib.Path(os.path.realpath(settings_path()))
    for _ in range(5):
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            raw = None
        data = json.loads(raw) if raw is not None else {}
        if not isinstance(data, dict):
            raise ValueError(f"{path} must hold a JSON object")
        perms = data.get("permissions")
        if perms is not None and (not isinstance(perms, dict) or not isinstance(perms.get("allow", []), list)):
            raise ValueError(f"{path}: permissions.allow must be a list")
        before = json.loads(json.dumps(data))
        change(data)
        if record is not None:
            record(data)
        if data == before:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.flowy{os.getpid()}")
        try:
            tmp.write_text(json.dumps(data, indent=2) + "\n")
            if raw is not None:
                os.chmod(tmp, path.stat().st_mode & 0o7777)
            try:
                again = path.read_bytes()
            except FileNotFoundError:
                again = None
            if again != raw:
                continue
            os.replace(tmp, path)
            return
        finally:
            if tmp.exists():
                tmp.unlink()
    raise OSError(f"{path} kept changing; gave up after 5 tries")


def apply_rules(g):
    """Add the grant's rules to permissions.allow. The grant file lists them before they are written. The caller holds
    the grant lock and the settings lock."""
    rules = rules_for(g)
    if not rules:
        return

    def change(data):
        allow = data.setdefault("permissions", {}).setdefault("allow", [])
        g["rules_added"] = [r for r in rules if r not in allow]
        allow.extend(g["rules_added"])

    def record(data):
        # the grant keeps the list of this try before the settings are written
        save_grant(g)

    try:
        _edit_settings(change, record)
    except BaseException:
        # settings were not replaced: the proposed rules are not ours, so the grant must not claim them
        g["rules_added"] = []
        try:
            save_grant(g)
        except Exception:
            pass
        raise


def remove_rules(g):
    """Drop the rules the grant added from permissions.allow; everything else stays. Caller holds both locks."""
    added = g.get("rules_added") or []
    if not added:
        return

    def change(data):
        allow = (data.get("permissions") or {}).get("allow")
        if isinstance(allow, list):
            allow[:] = [r for r in allow if r not in added]

    _edit_settings(change)


def _drop_rules(g, have_settings_lock):
    """Remove the grant's rules; the settings lock is taken only when there is something to remove."""
    if not (g or {}).get("rules_added"):
        return
    if have_settings_lock:
        remove_rules(g)
    else:
        with flowy_config.settings_lock(settings_path()):
            remove_rules(g)


def _sweep_locked(now=None, have_settings_lock=False):
    g = load_raw()
    if g is not None and _expired(g, now or _now()):
        _drop_rules(g, have_settings_lock)
        grant_path().unlink(missing_ok=True)


def sweep(now=None):
    """Remove the rules of an expired grant and its file. Cheap when there is nothing to do; errors propagate."""
    p = grant_path()
    if not p.exists():
        return
    g = load_raw()
    if g is not None and not _expired(g, now or _now()):
        return
    with grant_lock():
        _sweep_locked(now)


def _safe_sweep():
    try:
        sweep()
    except Exception as e:
        print(f"flowy away: sweep failed: {e}", file=sys.stderr)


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
    lines += _approval_lines(g)
    lines += _decision_lines(g)
    return lines


def _decision_lines(g):
    """The plan decisions logged in the grant's workspace since the grant started (answers.jsonl of each feature)."""
    import flowy_answers
    try:
        started = _parse(g["created"])
    except (ValueError, TypeError):
        return ["decisions: grant start unreadable"]
    out, bad = [], 0
    for path in sorted(pathlib.Path(g["workspace"]).glob("features/*/answers.jsonl")):
        records, skipped = flowy_answers.read(path.parent)
        bad += skipped
        for r in records:
            if r.get("kind") != "plan-approval":
                continue  # another kind of answer
            if (r.get("answer") not in ("approved", "rejected") or not isinstance(r.get("by"), str)
                    or not isinstance(r.get("route"), str) or not isinstance(r.get("rules"), list)):
                bad += 1
                continue
            try:
                ts = _parse(r["ts"])
            except (KeyError, ValueError, TypeError):
                bad += 1
                continue
            if ts < started:
                continue
            cost = r.get("cost_usd")
            rules = r["rules"]
            out.append((ts, f"decision: {path.parent.name} {r['answer']} by {r['by']} route {r['route']} "
                            f"[{', '.join(str(x) for x in rules)}] "
                            f"cost {'-' if cost is None else f'{cost:g}' if isinstance(cost, (int, float)) and not isinstance(cost, bool) else cost}"))
    lines = [x for _, x in sorted(out, key=lambda t: t[0])]
    if not lines:
        lines.append("decisions: none")
    if bad:
        lines.append(f"decisions: {bad} malformed line(s) skipped")
    return lines


def _approval_lines(g):
    """One line per approval of the grant: feature, approver, time; a changed plan is named."""
    import flowy_approval  # here: flowy_approval imports this module
    out = []
    for item in g.get("approvals") or []:
        if not isinstance(item, dict):
            continue
        line = f"approval: {item.get('feature')} by {item.get('approver')} at {item.get('ts')}"
        changed = False
        try:
            folder = pathlib.Path(str(item.get("feature")))
            if not folder.is_absolute():
                folder = pathlib.Path(g["workspace"]) / "features" / folder
            if not folder.is_dir():
                pass  # moved or deleted: nothing is established
            elif item.get("plan_sha"):
                changed = flowy_approval.plan_sha(folder) != item["plan_sha"]
            else:
                st = flowy_statefile.load(folder)
                changed = flowy_approval.plan_changed(folder, st)
        except Exception:
            pass
        if changed:
            line += " (plan changed since approval)"
        out.append(line)
    return out


def operator_refusal():
    """The text that refuses a command needing the developer at a terminal, or None (stub: task 5)."""
    return None


def operator_refusal():
    """Why this process is not the developer at a terminal (no terminal, or inside an agent session), else None."""
    if not sys.stdin.isatty():
        return "needs the developer at a terminal (stdin is not one)"
    for var in sorted(os.environ):
        if var in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "FLOWY_TASK_DIR") or var.startswith("CODEX_"):
            return f"refused inside an agent session ({var} is set)"
    return None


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
    refusal = operator_refusal()
    if refusal:
        return _err(refusal)
    try:
        sweep()
    except Exception as e:
        return _err(f"cannot clean up the expired grant: {e}")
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
    with grant_lock(), flowy_config.settings_lock(settings_path()):
        try:
            _sweep_locked(have_settings_lock=True)
        except Exception as e:
            return _err(f"cannot clean up the expired grant: {e}")
        if grant_path().exists():
            return _err("a grant appeared meanwhile: run `flowy away off` first")
        if _now() >= _parse(g["expires"]):
            return _err("the grant would already be expired; use a longer --for")
        real_expires = g["expires"]
        try:
            g["expires"] = _iso(_now())  # inactive (expired) while the settings are written
            save_grant(g)
            apply_rules(g)
            g["expires"] = real_expires
            save_grant(g)
        except Exception as e:
            g["expires"] = _iso(_now())
            try:
                save_grant(g)
                remove_rules(g)
                grant_path().unlink(missing_ok=True)
            except Exception as e2:
                print(f"flowy away: could not undo: {e2}; the expired grant stays for the sweep", file=sys.stderr)
            return _err(f"cannot add the permission rules: {e}")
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
            try:
                g["expires"] = _iso(_now())
                save_grant(g)
            except Exception as e:
                if g.get("rules_added"):
                    return _err(f"cannot revoke the grant: {e}; it is still active")
                # nothing to clean up: deleting the file is the revocation
                try:
                    p.unlink()
                except OSError as e2:
                    return _err(f"cannot revoke the grant: {e}; {e2}; it is still active")
            else:
                try:
                    _drop_rules(g, False)
                except Exception as e:
                    return _err(f"the grant is revoked, but the permission rules were not removed: {e}; "
                                "the next sweep retries")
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


def cmd_review(a):
    """`review <F>`: one approval round; flowy_away_review does every check."""
    feature = os.path.abspath(os.path.expanduser(a.feature))
    if not os.path.isdir(feature):
        return _err(f"review: the feature must be an existing folder: {a.feature}")
    import flowy_away_review
    return flowy_away_review.review(pathlib.Path(feature))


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
    rv = sub.add_parser("review", help="run one plan approval round of the plan_approver")
    rv.add_argument("feature")
    rv.set_defaults(fn=cmd_review)
    a = ap.parse_args(argv)
    if a.cmd not in ("on", "off"):
        _safe_sweep()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
