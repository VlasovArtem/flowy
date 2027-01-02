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


def _tracked(state):
    """Issue numbers the feature records for itself: its tasks' issues and the ones it added."""
    found = set()
    for t in ((state or {}).get("tasks") or {}).values():
        n = _number(t.get("issue")) if isinstance(t, dict) else None
        if n:
            found.add(n)
    added = (state or {}).get("added")
    for a in added if isinstance(added, list) else []:
        n = _number(a.get("issue") if isinstance(a, dict) else a)
        if n:
            found.add(n)
    return found


def _slug(gh, repo, cwd):
    """`owner/name` of the repository: `repo` itself, or (for the gh placeholder) what gh says of the checkout."""
    if "{" not in repo:
        return repo
    code, out, _ = gh(["repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"], cwd, TIMEOUT)
    return out.strip() if not code and out.strip() else None


def close_issues(gh, repo, feature_state, cwd=None):
    """Close the open sub-issues the feature tracks, then the parent when every linked sub-issue is closed.

    A linked open issue the feature does not track is left untouched and keeps the parent open; a child of another
    repository is refused before any write."""
    parent = _number((feature_state or {}).get("issue"))
    if parent is None:
        return {"ok": True, "skipped": "the feature has no parent issue"}
    pr = _number((feature_state or {}).get("pr"))
    comment = f"Closed by flowy lead after the merge of #{pr}." if pr else "Closed by flowy lead after the merge."
    try:
        slug = _slug(gh, repo, cwd)
        if slug is None:
            return {"ok": False, "reason": "the repository was not read"}
        code, out, err = gh(["api", f"repos/{repo}/issues/{parent}/sub_issues", "--method", "GET", "--paginate",
                             "-f", "per_page=100", "--jq", ".[] | {number,state,repository_url}"], cwd, TIMEOUT)
        if code:
            return {"ok": False, "reason": f"sub-issues of #{parent} not read: {_one(err) or code}"}
        subs = _lines(out)
    except (ValueError, OSError, TypeError) as exc:
        return {"ok": False, "reason": f"sub-issues of #{parent} not read: {_one(exc)}"}
    tracked = _tracked(feature_state)
    todo, failed, untracked = [], [], []
    for sub in subs:
        n = _number(sub.get("number")) if isinstance(sub, dict) else None
        if n is None:
            failed.append("?")
            continue
        url = str(sub.get("repository_url") or "")
        if url and not url.lower().endswith("/repos/" + slug.lower()):
            failed.append(f"#{n} (belongs to {url.rsplit('/repos/', 1)[-1]}, not {slug})")
        elif str(sub.get("state")).lower() != "closed":
            (todo if n in tracked else untracked).append(n)
    if failed:
        return {"ok": False, "reason": "not closed: " + ", ".join(failed)}
    for n in todo:
        code, _, err = gh(["issue", "close", str(n), *_repo_args(repo), "--comment", comment], cwd, TIMEOUT)
        if code:
            failed.append(f"#{n} ({_one(err)})")
    if failed:
        return {"ok": False, "reason": "not closed: " + ", ".join(failed)}
    if untracked:
        return {"ok": True, "skipped": "parent left open: " + ", ".join(f"#{n}" for n in untracked)
                + " is open and not a task of the feature"}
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


def recorded_sessions(fdir, issue_state, extra=()):
    """Session ids the feature recorded (orchestrator, tasks, `extra`) and the one the leader started; never the
    run's own. An unreadable feature state raises OSError/ValueError: the caller fails the command and retries."""
    ids = list(extra)
    st = flowy_statefile.load(fdir, repo=False)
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
