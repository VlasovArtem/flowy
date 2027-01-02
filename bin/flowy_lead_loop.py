#!/usr/bin/env python3
"""flowy lead run: the loop that gathers facts, calls `flowy_lead_step.step` and runs its commands (docs/leader.md, #873).

Only facts are read: state files of the feature folders (read-only), `gh pr view`, the checkout and the agterm tree.
No log text, session output or PR comment is a fact (ADR 0026). Every command is an executor that never raises and
answers `{id, ok, reason?, ...}`; `step` decides what the answer means."""
import argparse
import contextlib
import datetime as dt
import fcntl
import glob
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flowy_actions  # noqa: E402
import flowy_away  # noqa: E402
import flowy_commands  # noqa: E402
import flowy_config  # noqa: E402
import flowy_events  # noqa: E402
import flowy_github  # noqa: E402
import flowy_lead_after  # noqa: E402
import flowy_launch  # noqa: E402
import flowy_lead  # noqa: E402
import flowy_lead_ask  # noqa: E402
import flowy_lead_merge  # noqa: E402
import flowy_lead_plan  # noqa: E402
import flowy_lead_step as ls  # noqa: E402
import flowy_notify  # noqa: E402
import flowy_statefile  # noqa: E402

BIN = pathlib.Path(__file__).resolve().parent
TASK_DONE = ("merged", "released")
OPEN_NEED_DONE = ("answered", "closed", "done", "resolved")
RESTARTABLE_WAITS = ("checkout", "ff", "start")


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _one(text):
    return flowy_events.one_line(text)


# ---- feature facts (read-only) ----------------------------------------------------------------------------------

def _ticket_of(state):
    return flowy_lead.ticket_number(state) if isinstance(state, dict) else None


def _load(fdir):
    try:
        state = flowy_statefile.load(fdir, repo=False)
    except (OSError, ValueError):
        return None
    return state if isinstance(state, dict) else None


def find_folder(ws_dir, ticket, known=None):
    """(folder name, state) of the feature of `ticket`, the `known` folder first; (None, None) when there is none."""
    root = pathlib.Path(ws_dir) / "features"
    if known:
        state = _load(root / known)
        if state is not None and _ticket_of(state) == int(ticket):
            return known, state
    try:
        names = sorted(p.name for p in root.iterdir() if (p / "state.json").is_file())
    except OSError:
        return None, None
    for name in names:
        state = _load(root / name)
        if state is not None and _ticket_of(state) == int(ticket):
            return name, state
    return None, None


def coordinator_running(fdir):
    """Whether a coordinator holds coordinator.lock: a non-blocking probe that lets go at once."""
    try:
        fd = os.open(pathlib.Path(fdir) / "coordinator.lock", os.O_RDWR)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)
    return False


def _session_id(value):
    if isinstance(value, dict):
        value = value.get("session") or value.get("id")
    return value if isinstance(value, str) and value else None


def _pr_number(value):
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    found = re.search(r"(\d+)\s*$", str(value or ""))
    return int(found.group(1)) if found else None


def _plan_rows(fdir):
    """The number of `## Tasks` rows of 1_plan.md (table rows with a number in the first cell)."""
    try:
        text = (pathlib.Path(fdir) / "1_plan.md").read_text(encoding="utf-8")
    except (OSError, ValueError):
        return 0
    rows, inside = 0, False
    for line in text.splitlines():
        if line.startswith("## "):
            inside = line.strip().lower() == "## tasks"
        elif inside and line.lstrip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if cells and re.fullmatch(r"\d+", cells[0]):
                rows += 1
    return rows


def _recorded_sessions(task_dir):
    """Ids of the sessions the task recorded (task-session.json, actions/<id>/session.json), read-only."""
    found = []
    paths = [task_dir / ".run" / "task-session.json"]
    try:
        paths += sorted((task_dir / ".run" / "actions").glob("*/session.json"))
    except OSError:
        pass
    for path in paths:
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and not rec.get("closed") and isinstance(rec.get("id"), str) and rec["id"]:
            found.append(rec["id"])
    return found


def _open_need_tasks(state):
    found = set()
    for need in state.get("needs") or []:
        if isinstance(need, dict) and not need.get("answer") and need.get("status") not in OPEN_NEED_DONE:
            found.add(str(need.get("task")))
    return found


def _open_needs(fdir, state):
    """[{id, task, plain}] of the open needs of the feature; `plain` says a model may answer it (task 8)."""
    found = []
    for need in state.get("needs") or []:
        if not isinstance(need, dict) or need.get("answer") or need.get("status") in OPEN_NEED_DONE:
            continue
        if not isinstance(need.get("id"), str) or need.get("task") is None:
            continue
        item = {"id": need["id"], "task": need["task"]}
        item["plain"] = flowy_lead_ask.plain_question(fdir, state, item)
        found.append(item)
    return found


def feature_facts(ws_dir, ticket, known=None):
    """Facts of the feature folder of `ticket` (see flowy_lead_step's docstring); None when there is no folder."""
    name, state = find_folder(ws_dir, ticket, known)
    if name is None:
        return None
    fdir = pathlib.Path(ws_dir) / "features" / name
    local = {}
    try:
        local = json.loads((fdir / "state.local.json").read_text(encoding="utf-8"))  # statefile-ok: read-only orchestrator id
    except (OSError, ValueError):
        pass
    orch = _session_id((local if isinstance(local, dict) else {}).get("orchestrator")) \
        or _session_id(state.get("orchestrator"))
    raw = state.get("tasks") if isinstance(state.get("tasks"), dict) else {}
    needs = _open_need_tasks(state)
    tasks, sessions, prs = {}, [], []
    for n, t in raw.items():
        if not isinstance(t, dict):
            continue
        flow = t.get("flow") if isinstance(t.get("flow"), dict) else None
        tasks[str(n)] = {
            "stage": t.get("stage"),
            "flow_done": None if flow is None else flow.get("step") == "done",
            "open_action": bool(flow and (flow.get("open") or flow.get("step") == "waiting")) or str(n) in needs,
            "deps_merged": True, "waits_base_merge": False}
        sid = _session_id(t.get("session"))
        if sid:
            sessions.append(sid)
        sessions += _recorded_sessions(fdir / "tasks" / str(n))
    for n, t in raw.items():
        if not isinstance(t, dict):
            continue
        deps = [str(d) for d in t.get("depends") or []]
        mine = tasks[str(n)]
        mine["deps_merged"] = all((raw.get(d) or {}).get("stage") in TASK_DONE for d in deps)
        # a dependency whose work is finished but whose PR is not merged: the next task waits for that merge
        mine["waits_base_merge"] = any((raw.get(d) or {}).get("stage") not in TASK_DONE and
                                       tasks.get(d, {}).get("flow_done") is True for d in deps)
    live_tasks = [t for t in tasks.values() if t["stage"] != "closed"]
    branch = state.get("branch") or None
    if branch:  # task PRs go into the feature branch: only the feature PR counts, and only once it is recorded
        prs = [p for p in (_pr_number(state.get("pr")),) if p is not None]
    else:
        prs = [p for p in (_pr_number((t or {}).get("pr")) for t in raw.values() if isinstance(t, dict))
               if p is not None]
    return {"folder": name, "stage": state.get("stage"), "session": orch, "sessions": sessions,
            "planner_live": None, "branch": branch, "pr_numbers": prs,
            "coordinator_running": coordinator_running(fdir),
            "all_tasks_merged": bool(live_tasks) and all(t["stage"] in TASK_DONE for t in live_tasks),
            "partial_plan": _plan_rows(fdir) > len(tasks), "tasks": tasks, "base_prs": [],
            "needs": _open_needs(fdir, state)}


# ---- PR, checkout, agterm facts -----------------------------------------------------------------------------------

def _failed_run(rollup):
    """The Actions run id of the latest check that failed (not of the latest check: a green lint run must not hide it)."""
    best = None
    for c in rollup or []:
        if not isinstance(c, dict) or c.get("__typename") == "StatusContext" or "context" in c:
            continue
        if c.get("status") != "COMPLETED" or c.get("conclusion") in flowy_commands.OK_CONCLUSIONS:
            continue
        found = flowy_commands.RUN_RE.search(str(c.get("detailsUrl") or ""))
        if found and (best is None or str(c.get("startedAt") or "") >= best[0]):
            best = (str(c.get("startedAt") or ""), int(found.group(1)))
    return best[1] if best else None


def pr_facts(gh, repo, pr):
    """Facts of one PR: state, head, CI (with the Actions run and its attempt), conflict and behind."""
    fields = f"{flowy_commands.VIEW_FIELDS},mergeable,mergeStateStatus,mergeCommit"
    out = {"pr": pr, "state": "unknown", "head": None, "draft": False, "ci": None, "run": None, "attempt": None,
           "conflict": False, "behind": False}
    try:
        code, text, err = gh(["pr", "view", str(pr), "--json", fields], repo, 60)
        if code:
            out["error"] = _one(err) or f"gh exit {code}"
            return out
        view = json.loads(text)
        ci, run = flowy_commands.ci_of(view.get("statusCheckRollup"))
    except (ValueError, TypeError, AttributeError, OSError, subprocess.SubprocessError,
            flowy_commands.PollError) as exc:
        out["error"] = _one(exc)
        return out
    merged = bool(view.get("mergedAt")) or view.get("state") == "MERGED"
    run_id = _failed_run(view.get("statusCheckRollup")) if ci == "failed" else None
    out["base"] = view.get("baseRefName") if isinstance(view.get("baseRefName"), str) else None
    out.update(state="merged" if merged else str(view.get("state") or "unknown").lower(),
               head=view.get("headRefOid"), draft=bool(view.get("isDraft")), ci=ci, run=run_id,
               conflict=view.get("mergeable") == "CONFLICTING", behind=view.get("mergeStateStatus") == "BEHIND")
    commit = view.get("mergeCommit")
    out["merged_sha"] = commit.get("oid") if merged and isinstance(commit, dict) else None
    if ci == "failed" and run_id is not None:
        try:
            code, text, _ = gh(["run", "view", str(run_id), "--json", "attempt"], repo, 60)
            attempt = json.loads(text).get("attempt") if not code else None
            out["attempt"] = attempt if isinstance(attempt, int) else 1
        except (ValueError, AttributeError, OSError, subprocess.SubprocessError):
            out["attempt"] = 1
    return out


def make_gh(ws_name):
    def gh(args, cwd, timeout):
        try:
            r = flowy_github.run_gh(list(args), cwd=cwd, workspace=ws_name, timeout=timeout)
        except (flowy_github.GitHubError, OSError, subprocess.SubprocessError) as exc:
            return 1, "", _one(exc)
        return r.returncode, r.stdout, r.stderr
    return gh


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=120)


def checkout(repo, base):
    """{on_base, clean} of the workspace checkout; None when git cannot tell."""
    try:
        head = _git(repo, "symbolic-ref", "--short", "-q", "HEAD")
        status = _git(repo, "status", "--porcelain")
    except (OSError, subprocess.SubprocessError):
        return None
    if status.returncode:
        return None
    return {"on_base": head.returncode == 0 and head.stdout.strip() == base, "clean": not status.stdout.strip()}


def tree():
    """{session id: {name, status, window, live}} over every open agterm window; None when anything cannot be read."""
    try:
        r = flowy_actions.agtermctl(["window", "list", "--json"], None)
        if r.returncode:
            return None
        wl = json.loads(r.stdout)
        windows = [w["id"] for w in ((wl or {}).get("result") or {}).get("windows", []) if w.get("open")] or [None]
        found = {}
        for wid in windows:
            r = flowy_actions.agtermctl(["tree", "--json"], wid)
            if r.returncode:
                return None
            for ws in json.loads(r.stdout)["result"]["tree"]["workspaces"]:
                for s in ws["sessions"]:
                    fg = s.get("foreground") or []
                    found[s["id"]] = {"name": s.get("name"), "status": s.get("status"), "window": wid,
                                      "live": not (bool(s.get("commandWait")) and not fg)}
        return found
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def run_cost(ws_dir, run_dir, folders):
    """Sum of models[*].usd of the cost snapshots under the run's feature folders and the run folder, each folder
    read under the shared recorder lock (as flowy_away.recorded_cost); None when no consistent total can be read."""
    dirs = []
    for folder in folders:
        dirs += sorted(pathlib.Path(ws_dir, "features", folder).glob("**/cost"))
    dirs.append(pathlib.Path(run_dir) / "cost")
    total = 0.0
    try:
        for cdir in dirs:
            if not cdir.is_dir():
                continue
            for snap in flowy_away._snapshots_locked(cdir):
                for m in snap["models"].values():
                    usd = m.get("usd") if isinstance(m, dict) else None
                    if isinstance(usd, (int, float)) and not isinstance(usd, bool):
                        total += usd
    except (OSError, flowy_away.CostReadError):
        return None
    return total


# ---- executors ------------------------------------------------------------------------------------------------------

def _ff(cmd, ctx):
    base = ctx.base
    remote = _git(ctx.repo, "remote", "get-url", "origin")
    if remote.returncode:
        return {"ok": False, "reason": "the checkout has no origin remote to fetch the base from"}
    fetched = _git(ctx.repo, "fetch", "origin", base)
    if fetched.returncode:
        return {"ok": False, "reason": f"git fetch failed: {_one(fetched.stderr)}"}
    co = checkout(ctx.repo, base)
    if co is None:
        return {"ok": False, "reason": "the checkout cannot be read"}
    if not co["on_base"]:
        return {"ok": False, "reason": f"checkout is not on {base}"}
    if not co["clean"]:
        return {"ok": False, "reason": "checkout has changes"}
    merged = _git(ctx.repo, "merge", "--ff-only", f"origin/{base}")
    if merged.returncode:
        return {"ok": False, "reason": f"cannot fast-forward to origin/{base}: {_one(merged.stderr or merged.stdout)}"}
    head, want = _git(ctx.repo, "rev-parse", "HEAD"), _git(ctx.repo, "rev-parse", f"origin/{base}")
    if head.returncode or want.returncode or head.stdout.strip() != want.stdout.strip():
        return {"ok": False, "reason": f"checkout is not at origin/{base} (it is ahead)"}
    return {"ok": True}


def start_brief(ticket):
    """The brief text of a feature start: the ticket only."""
    return f"Run /flowy-feature {ticket}\nRules: flowy lead rules {ticket}\n"


@contextlib.contextmanager
def keep_awake(setting, platform=sys.platform, popen=subprocess.Popen):
    """`caffeinate -di` while the body runs, on macOS when the setting is true."""
    proc = None
    if setting and platform == "darwin":
        try:
            proc = popen(["caffeinate", "-di", "-w", str(os.getpid())])
        except OSError as exc:
            print(f"flowy lead run: cannot keep the machine awake: {exc}", file=sys.stderr)
    try:
        yield
    finally:
        if proc is not None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001 - never fail the run over caffeinate
                pass


def _start(cmd, ctx):
    n = cmd["issue"]
    if cmd.get("refresh"):  # a delayed or recovered launch: the checkout may have changed since the first ff
        ff = _ff(cmd, ctx)
        if not ff.get("ok"):
            return {"ok": False, "reason": f"fast-forward refused: {ff.get('reason', '')}"}
    name = f"lead-{ctx.run}-{n}"
    brief = pathlib.Path(ctx.run_dir) / "briefs" / f"{n}.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text(start_brief(n))
    spawn = os.environ.get("FLOWY_LEAD_SPAWN") if os.environ.get("FLOWY_TEST") == "1" else None
    argv = [*flowy_launch.script_argv(spawn or BIN / "flowy-spawn"), "--top", "--unbound", "--name", name, "--role", "planner",
            "--step", "lead-start", "--brief", str(brief), "--cwd", str(ctx.repo)]
    env = dict(os.environ, FLOWY_TASK_DIR=str(ctx.run_dir), FLOWY_WS=str(ctx.ws_name))
    try:
        r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return {"ok": False, "reason": "flowy-spawn timed out after 60 s", "ambiguous": True}
    if r.returncode:
        return {"ok": False, "reason": _one(r.stderr or r.stdout) or f"flowy-spawn exited {r.returncode}"}
    lines = [x.strip() for x in (r.stdout or "").splitlines() if x.strip()]
    if not lines:
        return {"ok": False, "reason": "flowy-spawn printed no session id"}
    return {"ok": True, "session": lines[-1], "name": name}


def _close(cmd, ctx):
    flowy_actions.TREES.clear()
    why = flowy_actions.close_one(cmd["session"], cmd.get("window"))
    return {"ok": True} if why is None else {"ok": False, "reason": _one(why)}


def _rerun(cmd, ctx):
    gh = getattr(ctx, "gh", None) or make_gh(ctx.ws_name)
    code, _, err = gh(["run", "rerun", str(cmd["run"]), "--failed"], ctx.repo, 60)
    return {"ok": True} if not code else {"ok": False, "reason": _one(err) or f"gh exit {code}"}


def _notify(cmd, ctx):
    flowy_notify.send(ctx.run_dir, [(cmd.get("title") or "flowy lead", cmd.get("body") or "")])
    return {"ok": True}


def _report(cmd, ctx):
    try:
        flowy_lead.write_report(ctx.run_dir, ctx.state, ctx.plan)
    except (OSError, ValueError) as exc:
        return {"ok": False, "reason": _one(f"report.md not written: {exc}")}
    return {"ok": True}


def _baseline(cmd, ctx):
    """The hashes of the plan files of the feature, taken at its first in-progress (read-only, safe to repeat)."""
    name, _ = find_folder(ctx.ws_dir, cmd["issue"])
    if name is None:
        return {"ok": False, "reason": "no feature folder"}
    return {"ok": True, "baseline": flowy_lead_merge.baseline(pathlib.Path(ctx.ws_dir) / "features" / name)}


def _merge(cmd, ctx):
    return flowy_lead_merge.merge(ctx, cmd["issue"], cmd["pr"], cmd.get("head"))


SLUG = "{owner}/{repo}"  # gh fills it from the checkout given as cwd


def _gh(ctx):
    return getattr(ctx, "gh", None) or make_gh(ctx.ws_name)


def _base_ci(cmd, ctx):
    status, detail = flowy_lead_after.base_ci(_gh(ctx), SLUG, cmd["sha"], cwd=ctx.repo)
    return {"ok": True, "ci": status, "detail": detail}


def _close_issues(cmd, ctx):
    name, state = find_folder(ctx.ws_dir, cmd["issue"])
    if name is None:
        return {"ok": False, "reason": "no feature folder"}
    state = dict(state, pr=cmd.get("pr"), issue=flowy_lead.ticket_number(state) or state.get("issue"))
    return flowy_lead_after.close_issues(_gh(ctx), SLUG, state, cwd=ctx.repo)


def _close_sessions(cmd, ctx):
    name, _ = find_folder(ctx.ws_dir, cmd["issue"])
    if name is None:
        return {"ok": False, "reason": "no feature folder: its sessions are not known"}
    fdir = pathlib.Path(ctx.ws_dir) / "features" / name
    extra = []
    for task in sorted((fdir / "tasks").glob("*")) if (fdir / "tasks").is_dir() else []:
        extra += _recorded_sessions(task)
    try:
        ids = flowy_lead_after.recorded_sessions(fdir, ctx.state["issues"].get(str(cmd["issue"])) or {}, extra)
    except (OSError, ValueError) as exc:
        return {"ok": False, "reason": _one(f"the feature state was not read: {exc}")}
    if not ids:
        return {"ok": True, "closed": []}
    found = tree() or {}
    flowy_actions.TREES.clear()
    return flowy_lead_after.close_sessions(ids, flowy_actions.close_one,
                                           {i: s.get("window") for i, s in found.items()})


def _cleanup(cmd, ctx):
    name, _ = find_folder(ctx.ws_dir, cmd["issue"])
    if name is None:
        return {"ok": True, "skipped": "no feature folder"}
    return flowy_lead_after.cleanup(pathlib.Path(ctx.ws_dir) / "features" / name)


def _ask(cmd, ctx):
    return flowy_lead_ask.ask(ctx, cmd["issue"], {"id": cmd["need"], "task": cmd["task"]})


EXEC = {"ask": _ask, "base-ci": _base_ci, "close-issues": _close_issues, "close-sessions": _close_sessions,
        "cleanup": _cleanup, "ff": _ff, "start": _start, "close-session": _close, "rerun": _rerun, "notify": _notify,
        "report": _report, "baseline": _baseline, "merge": _merge}


def execute(cmd, ctx):
    """Run one command; the answer is `{id, ok, reason?, ...}`. Never raises."""
    try:
        got = EXEC[cmd["type"]](cmd, ctx)
    except KeyError:
        got = {"ok": False, "reason": f"unknown command {cmd.get('type')}"}
    except (OSError, ValueError, subprocess.SubprocessError, flowy_actions.ActionError) as exc:
        got = {"ok": False, "reason": _one(f"{type(exc).__name__}: {exc}")}
    except Exception as exc:  # an executor must not end the run; step sees a failed result
        got = {"ok": False, "reason": _one(f"{type(exc).__name__}: {exc}")}
    got.setdefault("reason", "")
    return dict(got, id=cmd.get("id"))


# ---- the loop ---------------------------------------------------------------------------------------------------------

class Loop:
    def __init__(self, ws_dir, run, poll=60.0, clock=None, sleep=None):
        self.ws_dir, self.run_name, self.poll = pathlib.Path(ws_dir), run, poll
        self.clock = clock or _now
        self.sleep = sleep or time.sleep
        self.first = True
        self.folders = {}
        self.report_error = None
        self.keep_awake = False  # main sets it from leader.keep_awake

    def setup(self):
        self.rd = flowy_lead.run_dir(self.ws_dir, self.run_name)
        self.plan, self.record = flowy_lead_plan.verify(self.ws_dir, self.run_name)
        self.state = flowy_lead.load_state(self.rd) or ls.new_state(self.plan, self.clock())
        self.ws_name = flowy_lead_plan.ws_name(self.ws_dir)
        self.repo = flowy_lead.ws_get(self.ws_name, "repo") or str(self.ws_dir)
        self.gh = make_gh(self.ws_name)
        self.ctx = types.SimpleNamespace(ws_dir=self.ws_dir, run=self.run_name, run_dir=self.rd, plan=self.plan,
                                         repo=self.repo, ws_name=self.ws_name, base=self.plan["base"],
                                         state=self.state, gh=self.gh, record=self.record,
                                         folders=self.folders)

    def run(self):
        with keep_awake(self.keep_awake):
            self.setup()
            while True:
                if self.pass_():
                    return
                self.sleep(self.poll)

    def commit(self, state, decisions):
        self.state = state
        self.ctx.state = state
        flowy_lead.save_state(self.rd, state, decisions)

    def finished(self):
        status = str(self.state.get("status"))
        return (status == "done" or status.startswith("stopped")) and not self.state["outbox"]

    def pass_(self):
        now = self.clock()
        try:
            plan, record = flowy_lead_plan.verify(self.ws_dir, self.run_name)
            if plan != self.plan:  # a re-confirmed plan: the rules follow it before anything acts on it
                flowy_lead.write_rules(self.rd, plan)
            self.plan, self.record = plan, record
            self.ctx.plan, self.ctx.record = self.plan, self.record
        except flowy_lead_plan.PlanError as exc:
            state, _, decs = ls.halt(self.state, "stopped: plan changed", now, self.plan)
            self.commit(state, decs + [{"ts": now, "issue": None, "what": "plan check", "reason": _one(exc),
                                        "by": "script"}])
        else:
            if self.state.get("status") != "done":  # a done run only drains what it left (its report)
                facts = self.gather()
                if self.first:
                    self.first = False
                    state, _, decs = ls.recover(self.state, facts, now, self.plan)
                    self.commit(state, decs)
                state, _, decs = ls.step(self.state, {"type": "facts", "facts": facts}, now, self.plan)
                self.commit(state, decs)
        self.drain()
        self.first = False
        return self.finished()

    def drain(self):
        tried, merged_now = set(), False
        while True:
            cmd = next((c for c in self.state["outbox"] if c["id"] not in tried), None)
            if cmd is None:
                return
            tried.add(cmd["id"])
            if cmd.get("cancelled"):
                res = {"id": cmd["id"], "ok": False, "reason": "the run stopped"}
            elif cmd["type"] not in EXEC:
                res = {"id": cmd["id"], "ok": False, "reason": f"unknown command {cmd['type']}"}
            elif cmd["type"] == "ask" and self.state.get("status") != "running":
                # a paused or stopped run (or one whose plan check failed) starts no model
                res = {"id": cmd["id"], "ok": False, "released": True, "reason": "the run is not running"}
            elif cmd["type"] == "merge" and (self.state.get("status") != "running" or merged_now):
                # a paused or stopped run writes nothing remote, and after a merge the next waits for its base CI:
                # the intent is released, not executed
                why = "the run is not running" if self.state.get("status") != "running" else \
                    "an earlier merge of this pass must pass its base CI first"
                res = {"id": cmd["id"], "ok": False, "refused": why, "released": True, "reason": why}
            else:
                res = execute(cmd, self.ctx)
            merged_now = merged_now or (cmd["type"] == "merge" and bool(res.get("ok")))
            if cmd["type"] == "report" and not res.get("ok"):
                self.report_error = res.get("reason") or "report.md not written"
            if cmd["type"] == "start" and res.get("ok") and cmd.get("issue") is not None:
                # the id is on disk before step sees it: a death in between must not start a second session
                kept = json.loads(json.dumps(self.state))
                kept["issues"][str(cmd["issue"])]["start_result"] = {"id": res.get("session")}
                self.commit(kept, [])
            state, _, decs = ls.step(self.state, dict(res, type="result"), self.clock(), self.plan)
            self.commit(state, decs)

    def gather(self):
        raw = tree()
        live = None if raw is None else {i: {"name": s["name"], "status": s["status"], "window": s["window"]}
                                         for i, s in raw.items() if s["live"]}
        features, folders = {}, []
        for entry in self.plan["issues"]:
            n = entry["number"]
            iss = self.state["issues"][str(n)]
            f = feature_facts(self.ws_dir, n, self.folders.get(str(n)))
            if f is None:
                continue
            self.folders[str(n)] = f["folder"]
            folders.append(f["folder"])
            if iss["status"] in ls.FINISHED and not ls.after_open(iss):
                continue
            numbers = f.pop("pr_numbers")
            prs = [pr_facts(self.gh, self.repo, p) for p in numbers]
            f["base_prs"] = [p for p in prs if p.get("base") in (None, self.plan["base"])]  # into git.base only
            sess = iss.get("session")
            sid = sess.get("id") if isinstance(sess, dict) else sess
            ids = [i for i in (sid, f.get("session")) if i]
            f["planner_live"] = None if live is None else any(i in live for i in ids)
            features[str(n)] = f
        granted, why = flowy_away.check("merge", self.ws_dir)
        return {"checkout": checkout(self.repo, self.plan["base"]), "base_ci": "failed" if ls.ci_failed(self.state) else "none",
                "grant": {"ok": bool(granted), "reason": why},
                "cost": run_cost(self.ws_dir, self.rd, folders), "features": features, "live_sessions": live}


# ---- the command ----------------------------------------------------------------------------------------------------

def _open_state(rd, plan, flag, now):
    """(state, decisions): the saved state (a stopped run is reopened) or a new one."""
    state = flowy_lead.load_state(rd)
    decs = []
    if state is None:
        state = ls.new_state(plan, now)
    elif str(state.get("status")).startswith("stopped"):
        decs.append({"ts": now, "issue": None, "what": "run running", "reason": f"reopened after {state['status']}",
                     "by": "script"})
        state["status"], state["stopped"] = "running", None
        for n, iss in state["issues"].items():
            if iss.get("status") == "waiting" and iss.get("wait") in RESTARTABLE_WAITS:
                reason = iss.get("reason", "")
                state["issues"][n] = {k: v for k, v in iss.items() if k in ("session",)} | {"status": "todo"}
                decs.append({"ts": now, "issue": int(n), "what": "status todo", "reason": f"reopened: {reason}",
                             "by": "script"})
    ls.recheck_failed_ci(state)  # an explicit resume looks at a red base commit again
    state["leader_model"] = flowy_lead_plan.leader_model(plan, state.get("leader_model"), flag)
    return state, decs


def main(argv):
    ap = argparse.ArgumentParser(prog="flowy lead run", description="run a confirmed plan, one issue at a time")
    ap.add_argument("run")
    ap.add_argument("--leader-model", default=None)
    ap.add_argument("--poll", type=float, default=60.0, help="seconds between two passes")
    a = ap.parse_args(argv)
    if not flowy_actions.agterm_inside():
        print("flowy lead run needs agterm", file=sys.stderr)
        return 2
    try:
        ws = flowy_lead.ws_dir()
        flowy_lead_plan.check_run(a.run)
        plan, _ = flowy_lead_plan.verify(ws, a.run)
        rd = flowy_lead.run_dir(ws, a.run)
        with flowy_lead.RunLock(rd):
            state, decs = _open_state(rd, plan, a.leader_model, _now())
            flowy_lead.write_rules(rd, plan)  # before the state is published: a failed write leaves a stopped run stopped
            flowy_lead.save_state(rd, state, decs)
            if state.get("status") != "done" or state.get("outbox"):
                loop = Loop(ws, a.run, poll=a.poll)
                loop.keep_awake = flowy_config.get("leader.keep_awake", ws)
                loop.run()
                if loop.report_error:
                    print(f"flowy lead run: {loop.report_error}", file=sys.stderr)
                    return 1
    except flowy_lead.LockHeld as exc:
        print(f"flowy lead run: {exc}", file=sys.stderr)
        return 1
    except (ValueError, flowy_lead_plan.PlanError, OSError) as exc:
        print(f"flowy lead run: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
