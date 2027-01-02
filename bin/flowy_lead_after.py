"""flowy lead: what the run does after a merge into the base branch (docs/leader.md, task 7 of 873).

Results are `{ok, reason?, ...}` dicts; nothing here raises. `repo` is `owner/name` or the literal `{owner}/{repo}`
(gh fills it from the checkout given as `cwd`)."""
import json
import os

import flowy_cleanup
import flowy_commands
import flowy_statefile

GOOD = ("success", "skipped", "neutral")
TIMEOUT = 60


def _lines(text):
    rows = []
    for line in (text or "").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _one(text):
    return " ".join(str(text or "").split())[:300]


def _repo_args(repo):
    return [] if "{" in repo else ["--repo", repo]


def base_ci(gh, repo, sha, cwd=None):
    """(status, detail): passed | failed (detail names the check) | pending | none | unknown."""
    args = ["api", f"repos/{repo}/commits/{sha}/check-runs?per_page=100", "--paginate", "--jq",
            ".check_runs[] | {name,status,conclusion}"]
    try:
        code, out, err = gh(args, cwd, TIMEOUT)
        if code:
            return "unknown", _one(err) or f"gh exit {code}"
        runs = _lines(out)
    except (ValueError, OSError, TypeError) as exc:
        return "unknown", _one(exc)
    if not runs or not all(isinstance(r, dict) for r in runs):
        return ("none", "") if not runs else ("unknown", "gh printed no JSON")
    for r in runs:
        if r.get("conclusion") not in GOOD and r.get("status") == "completed":
            return "failed", f"{r.get('name') or '?'}: {r.get('conclusion')}"
    for r in runs:
        if r.get("status") != "completed":
            return "pending", str(r.get("name") or "?")
    return "passed", ""


def _number(value):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def close_issues(gh, repo, feature_state, cwd=None):
    """Close the open sub-issues linked to the parent, then the parent when all of them are closed."""
    parent = _number((feature_state or {}).get("issue"))
    if parent is None:
        return {"ok": True, "skipped": "the feature has no parent issue"}
    pr = _number((feature_state or {}).get("pr"))
    comment = f"Closed by flowy lead after the merge of #{pr}." if pr else "Closed by flowy lead after the merge."
    try:
        code, out, err = gh(["api", f"repos/{repo}/issues/{parent}/sub_issues", "--paginate", "-f", "per_page=100",
                             "--jq", ".[] | {number,state}"], cwd, TIMEOUT)
        if code:
            return {"ok": False, "reason": f"sub-issues of #{parent} not read: {_one(err) or code}"}
        subs = _lines(out)
    except (ValueError, OSError, TypeError) as exc:
        return {"ok": False, "reason": f"sub-issues of #{parent} not read: {_one(exc)}"}
    failed = []
    for sub in subs:
        n = _number(sub.get("number")) if isinstance(sub, dict) else None
        if n is None:
            failed.append("?")
            continue
        if str(sub.get("state")).lower() == "closed":
            continue
        code, _, err = gh(["issue", "close", str(n), *_repo_args(repo), "--comment", comment], cwd, TIMEOUT)
        if code:
            failed.append(f"#{n} ({_one(err)})")
    if failed:
        return {"ok": False, "reason": "not closed: " + ", ".join(failed)}
    code, out, err = gh(["issue", "view", str(parent), *_repo_args(repo), "--json", "state"], cwd, TIMEOUT)
    if code:
        return {"ok": False, "reason": f"#{parent} not read: {_one(err) or code}"}
    try:
        state = str(json.loads(out).get("state")).lower()
    except (ValueError, AttributeError):
        return {"ok": False, "reason": f"#{parent} state not read"}
    if state == "closed":
        return {"ok": True}
    code, _, err = gh(["issue", "close", str(parent), *_repo_args(repo), "--comment", comment], cwd, TIMEOUT)
    if code:
        return {"ok": False, "reason": f"not closed: #{parent} ({_one(err)})"}
    return {"ok": True}


def _sid(value):
    if isinstance(value, dict):
        value = value.get("id") or value.get("session")
    return value if isinstance(value, str) and value else None


def recorded_sessions(fdir, issue_state):
    """Session ids the feature recorded (orchestrator, tasks) and the one the leader started; never the run's own."""
    ids = []
    try:
        st = flowy_statefile.load(fdir, repo=False)
    except (OSError, ValueError):
        st = {}
    if isinstance(st, dict):
        ids.append(_sid(st.get("orchestrator")))
        for t in (st.get("tasks") or {}).values():
            if isinstance(t, dict):
                ids.append(_sid(t.get("session")))
    sess = (issue_state or {}).get("session")
    if isinstance(sess, dict) and sess.get("started_by") == "lead":
        ids.append(_sid(sess))
    own = os.environ.get("AGTERM_SESSION_ID")
    out = []
    for sid in ids:
        if sid and sid != own and sid not in out:
            out.append(sid)
    return out


def close_sessions(ids, close, windows=None):
    """Close each id once through `close(id, window)` (None = closed, else why not); errors are collected."""
    errors, seen = [], []
    for sid in ids:
        if sid in seen:
            continue
        seen.append(sid)
        try:
            why = close(sid, (windows or {}).get(sid))
        except Exception as exc:  # noqa: BLE001 - one session must not stop the others
            why = f"{type(exc).__name__}: {exc}"
        if why:
            errors.append(f"{sid}: {_one(why)}")
    if errors:
        return {"ok": False, "reason": "not closed: " + "; ".join(errors)}
    return {"ok": True, "closed": seen}


def cleanup(fdir):
    """The existing `flowy-state cleanup --auto` when `cleanup.auto` allows it."""
    try:
        if not flowy_cleanup.load_settings(fdir).auto:
            return {"ok": True, "skipped": "cleanup.auto is off"}
        flowy_commands.cleanup_helper(fdir)
    except (flowy_commands.PollError, OSError, ValueError) as exc:
        return {"ok": False, "reason": _one(exc)}
    except Exception as exc:  # noqa: BLE001 - ConfigError and friends end as a failed result
        return {"ok": False, "reason": _one(exc)}
    return {"ok": True}
