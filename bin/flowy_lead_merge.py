#!/usr/bin/env python3
"""flowy lead: merge into git.base under the merge grant (docs/leader.md "Merging", ADR 0086, #873).

`gate(ctx, issue, pr)` checks every condition of AC-8 from facts (state.json, files, `gh`), never from a session's
claim, and fails closed on any read error. `merge(ctx, issue, pr)` runs the gate, then under the feature's
`.close.lock` reads the state again, marks a draft ready, reads the PR again and merges that head with
`--match-head-commit`. `ctx` has ws_dir, run_dir, plan, record (the confirmation), state, gh, repo."""
import hashlib
import json
import os
import pathlib
import re
import sys

BIN = pathlib.Path(__file__).resolve().parent
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))

import flowy_away  # noqa: E402
import flowy_commands  # noqa: E402
import flowy_events  # noqa: E402
import flowy_merge  # noqa: E402
import flowy_scope  # noqa: E402
import flowy_statefile  # noqa: E402

# the literal of bin/flowy-coordinator (SCOPE_WHY): a Files row with this reason was approved by the developer
SCOPE_WHY = "approved scope answer"
VIEW_FIELDS = f"{flowy_commands.VIEW_FIELDS},headRefName,isCrossRepository,changedFiles"
TIMEOUT = 60
CORE = ("0_specs.md", "1_plan.md")
TASK_VIEW_FIELDS = f"{VIEW_FIELDS},mergeCommit"
NO_BASELINE = "no baseline of the plan files is recorded"


class Refuse(Exception):
    def __init__(self, reason, pause=False):
        super().__init__(reason)
        self.reason, self.pause = reason, pause


def _one(text):
    return flowy_events.one_line(text)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def baseline(fdir):
    """{"0_specs.md": sha, "1_plan.md": sha, "adr/<name>": sha...} of the raw bytes.

    Both core files must be readable and so must every existing ADR draft: an OSError propagates (a missing `adr`
    folder only means there are no drafts)."""
    fdir = pathlib.Path(fdir)
    found = {name: _sha((fdir / name).read_bytes()) for name in CORE}
    adr = fdir / "adr"
    try:
        names = sorted(p.name for p in adr.iterdir() if p.is_file())
    except FileNotFoundError:
        names = []
    for name in names:
        found[f"adr/{name}"] = _sha((adr / name).read_bytes())
    return found


def _decode_all(text):
    """All JSON values of `gh api --paginate` output (one value per page), lists joined."""
    dec, pos, out = json.JSONDecoder(), 0, []
    text = text or ""
    while True:
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos >= len(text):
            return out
        value, pos = dec.raw_decode(text, pos)
        out += value if isinstance(value, list) else [value]


def _api_list(gh, repo, path):
    code, text, err = gh(["api", "--paginate", path], repo, TIMEOUT)
    if code:
        raise Refuse(f"gh api {path} failed: {_one(err) or f'exit {code}'}")
    try:
        items = _decode_all(text)
    except ValueError:
        raise Refuse(f"gh api {path}: the answer is not JSON") from None
    if not all(isinstance(i, dict) for i in items):
        raise Refuse(f"gh api {path}: unexpected answer")
    return items


def pr_files(gh, repo, pr):
    """The file entries of a PR (`filename`, `previous_filename`, ...) from every page; None when they cannot be read."""
    try:
        return _api_list(gh, repo, f"repos/{{owner}}/{{repo}}/pulls/{int(pr)}/files")
    except Refuse:
        return None


def _view(ctx, pr, fields=VIEW_FIELDS):
    code, text, err = ctx.gh(["pr", "view", str(pr), "--json", fields], ctx.repo, TIMEOUT)
    if code:
        raise Refuse(f"gh pr view {pr} failed: {_one(err) or f'exit {code}'}")
    try:
        view = json.loads(text)
    except ValueError:
        raise Refuse(f"gh pr view {pr}: the answer is not JSON") from None
    if not isinstance(view, dict):
        raise Refuse(f"gh pr view {pr}: unexpected answer")
    return view


def _load(fdir):
    try:
        state = flowy_statefile.load(fdir, repo=False)
    except (OSError, ValueError) as exc:
        raise Refuse(f"state.json is not readable: {_one(exc)}") from None
    if not isinstance(state, dict) or not isinstance(state.get("tasks"), dict):
        raise Refuse("state.json has no tasks")
    return state


def _folder(ctx, issue):
    import flowy_lead_loop
    name, _ = flowy_lead_loop.find_folder(ctx.ws_dir, issue)
    if name is None:
        raise Refuse(f"no feature folder of #{issue}")
    return pathlib.Path(ctx.ws_dir) / "features" / name


def _issue_entry(ctx, issue):
    for entry in ctx.plan.get("issues") or []:
        if entry.get("number") == issue:
            return entry
    raise Refuse(f"#{issue} is not in the plan")


def _live_tasks(state):
    return {str(n): t for n, t in state["tasks"].items() if isinstance(t, dict) and t.get("stage") != "closed"}


def _relevant(state, pr):
    """(kind, {task number: task}) of the PR: the feature PR holds all live tasks, a task PR only its task."""
    live = _live_tasks(state)
    if state.get("branch") and state.get("pr") == pr:
        return "feature", live
    mine = {n: t for n, t in live.items() if t.get("pr") == pr}
    if len(mine) == 1 and not state.get("branch"):
        return "task", mine
    raise Refuse(f"#{pr} is neither the feature PR nor a task PR into the base branch")


# ---- the local conditions (read from the feature folder; run again under the lock) ----------------------------------

def _approver(entry, state, issue):
    approval = state.get("plan_approval")
    if not isinstance(approval, dict) or not isinstance(approval.get("approver"), str) or not approval["approver"]:
        raise Refuse("the plan of the feature has no recorded approval")
    by = approval["approver"]
    if entry.get("approver") == "developer" and by != "developer":
        raise Refuse(f"plan of #{issue} approved by {by}, issue needs the developer", pause=True)
    if entry.get("approver") not in ("developer", "plan_approver"):
        raise Refuse(f"the approver rule of #{issue} is not known")


def _unchanged(ctx, issue, fdir, state, tasks):
    base = (ctx.state.get("issues", {}).get(str(issue)) or {}).get("baseline")
    if not isinstance(base, dict) or not all(name in base for name in CORE):
        raise Refuse(NO_BASELINE)
    now = baseline(fdir)
    for name in sorted(set(base) | set(now)):
        if base.get(name) != now.get(name):
            raise Refuse(f"{name} changed since the baseline")
    for n, t in sorted(_live_tasks(state).items()):
        if n not in tasks and not t.get("plan_hash") and t.get("stage") == "todo":
            continue  # not started yet, so no hash exists; the coordinator records it at its start (AC-8)
        try:
            got = _sha((fdir / "tasks" / n / "0_plan.md").read_bytes())
        except OSError:
            raise Refuse(f"tasks/{n}/0_plan.md is not readable") from None
        if got != t.get("plan_hash"):
            raise Refuse(f"tasks/{n}/0_plan.md does not match plan_hash")


def _flows(ctx, fdir, state, tasks):
    import flowy_lead_loop
    needs = flowy_lead_loop._open_need_tasks(state)
    requests = {str(r["payload"].get("task")) for r in state.get("requests") or []
                if isinstance(r, dict) and r.get("status") == "open" and isinstance(r.get("payload"), dict)}
    for n, t in sorted(tasks.items()):
        flow = t.get("flow")
        if not isinstance(flow, dict) or flow.get("step") != "done":
            raise Refuse(f"task {n}: the flow is not done")
        if flow.get("open") != []:
            raise Refuse(f"task {n} has an open action")
        attempt = t.get("attempt")
        fin = t.get("finished")
        if not (type(attempt) is int and type(flow.get("attempt")) is int and isinstance(fin, dict)
                and type(fin.get("attempt")) is int and fin["attempt"] == attempt):
            raise Refuse(f"task {n}: the review of the current attempt is not recorded as finished")
        if fin.get("open") != []:
            raise Refuse(f"task {n}: the review left open findings")
        if t.get("review_limit"):
            raise Refuse(f"task {n}: the review stopped at its round limit")
        if n in needs:
            raise Refuse(f"task {n} has an open need")
        if n in requests:
            raise Refuse(f"task {n} has an open request")
    for n in sorted(tasks):
        try:
            flowy_merge.ship_gate(fdir, n)
        except flowy_merge.Refused as exc:
            raise Refuse(f"task {n}: {_one(exc)}") from None


def _finished_head(fdir, n, task):
    try:
        attempt = task["attempt"]
        return (fdir / "tasks" / n / ".run" / f"final-a{attempt}.head").read_text(encoding="utf-8").strip()
    except (OSError, KeyError, TypeError):
        raise Refuse(f"task {n}: the finished head is not readable") from None


def _local(ctx, issue, pr, fdir, state):
    entry = _issue_entry(ctx, issue)
    if entry.get("merge") != "script":
        raise Refuse(f"the merge rule of #{issue} is not script")
    _approver(entry, state, issue)
    kind, tasks = _relevant(state, pr)
    _unchanged(ctx, issue, fdir, state, tasks)
    _flows(ctx, fdir, state, tasks)
    return kind, tasks


# ---- the live conditions ---------------------------------------------------------------------------------------------

def _heads(ctx, fdir, state, kind, tasks, view, pr):
    if kind == "task":
        (n, t), = tasks.items()
        want = _finished_head(fdir, n, t)
        if view.get("headRefOid") != want or not want:
            raise Refuse(f"head {view.get('headRefOid')} of #{pr} is not the finished head {want} of task {n}")
        return
    commits = _api_list(ctx.gh, ctx.repo, f"repos/{{owner}}/{{repo}}/pulls/{int(pr)}/commits")
    if not commits:
        raise Refuse(f"#{pr} has no commits")
    seen = {}
    for n, t in tasks.items():
        if isinstance(t.get("pr"), int):
            seen[n] = _view(ctx, t["pr"], TASK_VIEW_FIELDS)
    by_merge = {(v.get("mergeCommit") or {}).get("oid"): n for n, v in seen.items() if v.get("mergeCommit")}
    for c in commits:
        sha = c.get("sha")
        n = by_merge.get(sha) if sha else None
        if n is None:
            raise Refuse(f"commit {sha} is not a recorded task merge")
        tv = seen[n]
        want = _finished_head(fdir, n, tasks[n])
        if tv.get("state") != "MERGED":
            raise Refuse(f"task {n} PR #{tasks[n].get('pr')} is not merged")
        if tv.get("headRefOid") != want or not want:
            raise Refuse(f"task {n} PR #{tasks[n].get('pr')} was merged at {tv.get('headRefOid')}, "
                         f"not at its finished head {want}")


def _branches(ctx, state, kind, tasks, view):
    want = state.get("branch") if kind == "feature" else next(iter(tasks.values())).get("branch")
    if not want or view.get("headRefName") != want:
        raise Refuse(f"head branch {view.get('headRefName')} is not the recorded branch {want}")
    base = (ctx.record or {}).get("base")
    if not base or view.get("baseRefName") != base:
        raise Refuse(f"base branch {view.get('baseRefName')} is not the confirmed base {base}")
    if view.get("isCrossRepository") is not False:
        raise Refuse("the head is in another repository (cross-repository PR)")


def _scope(fdir, tasks):
    """(paths of the task Files tables, paths a scope row added, paths of 1_plan.md ## Paths)."""
    files, scoped = set(), set()
    for n in tasks:
        text = (fdir / "tasks" / n / "0_plan.md").read_text(encoding="utf-8")
        for cells in flowy_scope.table(flowy_scope.section(text, "Files", exact=True)):
            path = flowy_scope.literal_path(cells[0]) if cells else None
            if path is None:
                continue
            files.add(path)
            if len(cells) > 2 and cells[2] == SCOPE_WHY:
                scoped.add(path)
    paths = set()
    plan = (fdir / "1_plan.md").read_text(encoding="utf-8")
    for line in flowy_scope.section(plan, "Paths", exact=True).splitlines():
        cell = re.sub(r"^\s*(?:[-*]\s+|\d+\.\s+)?", "", line).strip()
        cell = cell.strip("|").split("|")[0].strip() if cell.startswith("|") else cell.split()[0] if cell else ""
        path = flowy_scope.literal_path(cell) if cell else None
        if path:
            paths.add(path)
    return files, scoped, paths


def _paths(ctx, fdir, tasks, view, pr):
    files = pr_files(ctx.gh, ctx.repo, pr)
    if files is None:
        raise Refuse(f"the changed files of #{pr} cannot be read")
    if view.get("changedFiles") != len(files):
        raise Refuse(f"the changed files list has {len(files)} entries, the PR says {view.get('changedFiles')}")
    names = []
    for f in files:
        name, old = f.get("filename"), f.get("previous_filename")
        if not (isinstance(name, str) and name) or (old is not None and not (isinstance(old, str) and old)):
            raise Refuse(f"the changed files of #{pr} hold an entry without a usable file name")
        if f.get("status") in ("renamed", "copied") and old is None:
            raise Refuse(f"the changed files of #{pr} hold a rename without previous_filename: {name}")
        names += [name] + ([old] if old else [])
    for name in names:
        if name.startswith(".github/workflows/"):
            raise Refuse(f"CI workflow change: {name}")
        if name == "flowy.yaml" or name.endswith("/flowy.yaml"):
            raise Refuse(f"flowy.yaml change: {name}")
    try:
        in_tasks, scoped, in_paths = _scope(fdir, tasks)
    except OSError as exc:
        raise Refuse(f"the plan files are not readable: {_one(exc)}") from None
    for name in names:
        if name not in in_tasks:
            raise Refuse(f"{name} is not in the Files tables of the task plans")
        if name not in in_paths and name not in scoped:
            raise Refuse(f"{name} is not in the ## Paths of 1_plan.md")


def _checks(ctx, view):
    required = (ctx.record or {}).get("required_checks")
    if not isinstance(required, list) or not required:
        raise Refuse("no required checks are confirmed")
    rollup = view.get("statusCheckRollup")
    if not isinstance(rollup, list):
        raise Refuse("the checks of the head cannot be read")
    for name in required:
        mine = [c for c in rollup if isinstance(c, dict) and (c.get("name") == name or c.get("context") == name)]
        if not mine:
            raise Refuse(f"required check {name} has not run on the head")
        for c in mine:
            if "context" in c and "name" not in c:
                ok, got = c.get("state") == "SUCCESS", c.get("state")
            else:
                ok, got = c.get("status") == "COMPLETED" and c.get("conclusion") == "SUCCESS", (
                    c.get("conclusion") or c.get("status"))
            if not ok:
                raise Refuse(f"required check {name} is not successful ({got})")


def _threads(ctx, view, pr):
    if not isinstance(view.get("reviewDecision"), str):
        raise Refuse("the review decision of the PR is missing")
    if view.get("reviewDecision") == "CHANGES_REQUESTED":
        raise Refuse("the PR has a change request")
    bases = []
    try:
        open_threads = flowy_commands.unresolved_of(ctx.gh, view, ctx.repo, TIMEOUT, pr, bases)
    except flowy_commands.PollError as exc:
        raise Refuse(f"the review threads cannot be read: {_one(exc)}") from None
    base = (ctx.record or {}).get("base")
    if any(b != base for b in bases):
        raise Refuse("the PR base changed during the last read")
    if open_threads:
        raise Refuse(f"{open_threads} unresolved review thread(s)")


def _gate(ctx, issue, pr):
    ok, why = flowy_away.check("merge", ctx.ws_dir)
    if not ok:
        raise Refuse(why)
    fdir = _folder(ctx, issue)
    state = _load(fdir)
    kind, tasks = _local(ctx, issue, pr, fdir, state)
    view = _view(ctx, pr)
    if view.get("state") != "OPEN" or view.get("mergedAt"):
        raise Refuse(f"#{pr} is not open")
    _heads(ctx, fdir, state, kind, tasks, view, pr)
    _branches(ctx, state, kind, tasks, view)
    _paths(ctx, fdir, tasks, view, pr)
    _checks(ctx, view)
    _threads(ctx, view, pr)
    head = view.get("headRefOid")
    if not isinstance(head, str) or not head:
        raise Refuse("the PR has no head")
    return {"head": head, "draft": bool(view.get("isDraft")), "kind": kind, "fdir": fdir}


def gate(ctx, issue, pr):
    """(ok, reason, facts): every condition of AC-8; the first failure is the reason. Writes nothing."""
    try:
        facts = _gate(ctx, issue, pr)
    except Refuse as exc:
        return False, exc.reason, ({"pause": True} if exc.pause else {})
    except (OSError, ValueError, KeyError, TypeError, AttributeError, flowy_away.CostReadError) as exc:
        return False, f"the gate cannot read a fact: {_one(exc)}", {}
    return True, "ok", facts


def _refused(reason, pause=False):
    out = {"ok": False, "refused": reason, "reason": reason}
    if pause:
        out["pause"] = True
    return out


def _locked(ctx, issue, pr, facts, expect):
    import flowy_lead_loop
    fdir = facts["fdir"]
    state = _load(fdir)
    kind, tasks = _local(ctx, issue, pr, fdir, state)
    seen = flowy_lead_loop.feature_facts(ctx.ws_dir, issue)
    if seen is None:
        raise Refuse(f"no feature folder of #{issue}")
    for n in tasks:
        t = (seen.get("tasks") or {}).get(n) or {}
        if t.get("flow_done") is not True or t.get("open_action"):
            raise Refuse(f"task {n}: the flow is not done or has an open action")
    head = facts["head"]
    if expect and expect != head:
        raise Refuse(f"head moved since the merge was decided ({expect} -> {head})")
    readied = False
    try:
        ok, why = flowy_away.check("merge", ctx.ws_dir)  # a grant that ended during the reads or the lock wait
        if not ok:
            raise Refuse(why)
        if facts["draft"]:
            code, _, err = ctx.gh(["pr", "ready", str(pr)], ctx.repo, TIMEOUT)
            if code:
                return {"ok": False, "failed": _one(err) or f"gh pr ready exited {code}",
                        "reason": "gh pr ready failed"}
            readied = True
        view = _view(ctx, pr)
        if view.get("headRefOid") != head:
            raise Refuse("head moved after ready" if facts["draft"] else "head moved before the merge")
        if view.get("isDraft") or view.get("state") != "OPEN":
            raise Refuse(f"#{pr} is still a draft or not open")
        _branches(ctx, state, kind, tasks, view)
        _checks(ctx, view)
        _threads(ctx, view, pr)
        ok, why = flowy_away.check("merge", ctx.ws_dir)
        if not ok:
            raise Refuse(why)
    except Refuse as exc:
        if readied:
            raise Refuse(f"{exc.reason} (the PR was already marked ready)", exc.pause) from None
        raise
    code, _, err = ctx.gh(["pr", "merge", str(pr), "--squash", "--match-head-commit", head], ctx.repo, 120)
    if code:
        line = next((x for x in (err or "").splitlines() if x.strip()), "") or f"gh pr merge exited {code}"
        return {"ok": False, "failed": _one(line), "reason": _one(line)}
    return {"ok": True, "merged": head}


def merge(ctx, issue, pr, head=None):
    """Merge the PR when the gate and a second check under `.close.lock` hold. One ready and one merge at most."""
    ok, reason, facts = gate(ctx, issue, pr)
    if not ok:
        return _refused(reason, facts.get("pause", False))
    try:
        with flowy_merge.close_lock(facts["fdir"]):
            return _locked(ctx, issue, pr, facts, head)
    except flowy_merge.Refused as exc:
        return _refused(_one(exc))
    except Refuse as exc:
        return _refused(exc.reason, exc.pause)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return _refused(f"the merge cannot read a fact: {_one(exc)}")
