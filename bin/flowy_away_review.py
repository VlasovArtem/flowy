"""`flowy away review <F>`: one plan approval round by a plan_approver session (ADR 0073).

Prints the last line `approved`, `notes <path>`, `failed`, `plan-failed` or `refused: <why>`. Every round that
opens ends approved, rejected or failed; the approval itself is written by `flowy-state approve` (it checks the grant).
"""
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import secrets
import signal
import subprocess
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flowy_approval  # noqa: E402
import flowy_agents  # noqa: E402
import flowy_answers  # noqa: E402
import flowy_away  # noqa: E402
import flowy_config  # noqa: E402
import flowy_engine  # noqa: E402
import flowy_labels  # noqa: E402
import flowy_route  # noqa: E402
import flowy_statefile  # noqa: E402

BIN = os.path.dirname(os.path.realpath(__file__))
FL = os.path.dirname(BIN)
ROUND_TIMEOUT_S = 1800
HOOK_GRACE_S = 60
STEP = "plan-approval"


def _state(fdir, *args):
    """bin/flowy-state <fdir> <args>."""
    return subprocess.run([sys.executable, os.path.join(BIN, "flowy-state"), str(fdir), *args],
                          capture_output=True, text=True)


def _timeout():
    """ROUND_TIMEOUT_S; the env FLOWY_AWAY_ROUND_TIMEOUT (tests) can only shorten it."""
    try:
        v = float(os.environ.get("FLOWY_AWAY_ROUND_TIMEOUT", ""))
        if 0 < v < ROUND_TIMEOUT_S:
            return v
    except ValueError:
        pass
    return ROUND_TIMEOUT_S


def run_spawn(argv, env, cwd, log, timeout=ROUND_TIMEOUT_S, grace=HOOK_GRACE_S):
    """Run argv in its own process group, `log` is an open file; ("exit", rc) or ("timeout", None).

    After a timeout the whole group gets SIGTERM, then SIGKILL when any member is left after `grace` seconds, also when
    the group leader (the flowy-spawn shell) has already exited."""
    p = subprocess.Popen(argv, env=env, cwd=cwd, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)

    def kill(sig):
        try:
            os.killpg(p.pid, sig)
            return True
        except ProcessLookupError:
            return False

    try:
        return "exit", p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        pass
    deadline = time.monotonic() + grace
    kill(signal.SIGTERM)  # the Stop hook of the session records its cost
    try:
        p.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        kill(signal.SIGKILL)
        p.wait()
        return "timeout", None
    # the leader is gone: wait for the rest of the group within the grace period, then kill what is left
    while time.monotonic() < deadline:
        try:
            os.killpg(p.pid, 0)
        except ProcessLookupError:
            return "timeout", None
        time.sleep(0.2)
    kill(signal.SIGKILL)
    return "timeout", None


def record_round_cost(fdir, session, cwd) -> bool:
    """Record the cost of the round's session from its transcript when no hook did; False when it could not."""
    import flowy_cost_explain
    transcript = flowy_cost_explain._transcript(session)
    if not transcript:
        print(f"flowy away: round {session}: no transcript, cost not recorded", file=sys.stderr)
        return False
    env = dict(os.environ, FLOWY_TASK_DIR=str(fdir), FLOWY_STEP=STEP)
    payload = {"transcript_path": str(transcript), "session_id": session, "cwd": str(cwd),
               "hook_event_name": "away-review"}
    try:
        subprocess.run([sys.executable, "-I", os.path.join(BIN, "flowy-cost.py"), "record"],
                       input=json.dumps(payload), env=env, text=True, capture_output=True)
    except OSError as e:
        print(f"flowy away: cost not recorded: {e}", file=sys.stderr)
        return False
    return flowy_approval.round_cost_recorded(fdir, session)


def _refuse(why):
    print(f"refused: {' '.join(str(why).split())}")
    return 2


def _read_state(fdir, tries=3):
    """state.json as a dict, or None when it cannot be read (after `tries` reads)."""
    for i in range(tries):
        try:
            st = flowy_statefile.load(pathlib.Path(fdir))
            if isinstance(st, dict):
                return st
        except (OSError, ValueError):
            pass
        if i + 1 < tries:
            time.sleep(0.2)
    return None


def _model(fdir):
    """The model of the plan_approver role exactly as `flowy ws agents.plan_approver.model` resolves it for the
    feature's workspace (bin/flowy-setup.py workspace-role: accounts, per-workspace roles, FLOWY_AGENT overrides), or None."""
    try:
        import flowy_accounts
        home = pathlib.Path.home()
        ws_dir = flowy_config.feature_workspace(fdir)[1]
        if ws_dir is None:
            return None
        ws_file = ws_dir / "flowy.yaml"
        text = ws_file.read_text(encoding="utf-8") if ws_file.exists() else ""
        # yq is needed only for a file that names agents or accounts: a bare workspace file holds neither
        cfg = flowy_config._read(ws_file) if "agents" in text or "accounts" in text else {}
        global_roles = flowy_agents.load_agents(flowy_agents.agents_path(home))
        accounts = flowy_accounts.workspace_accounts(cfg, home)
        allowed = [p for p in flowy_accounts.PROVIDERS if accounts.get(p)]
        roles = flowy_agents.effective_roles(cfg.get("agents") or {}, global_roles, allowed_providers=allowed or None)
        roles, _ = flowy_agents.override_roles(roles, os.environ.get("FLOWY_AGENT"), flowy_agents.planner_selector(), accounts)
        model = flowy_agents.resolve_key(roles, "agents.plan_approver.model")
    except Exception as e:
        print(f"flowy away: plan_approver model: {e}", file=sys.stderr)
        return None
    return model if isinstance(model, str) and model and len(model.split()) == 1 else None


def _next_review_number(fdir):
    nums = [int(p.stem.split("-")[1]) for p in (pathlib.Path(fdir) / "reviews").glob("plan-*.json")
            if p.stem.split("-")[1].isdigit()]
    return max(nums, default=0) + 1


def _brief(fdir, k, n, model, token):
    # the verdict commands are allowed by the grant's own permission rules (flowy_away.rules_for: `flowy away
    # approve|reject|review`), never by a flowy-spawn --allow
    fl = os.path.join(FL, "bin", "flowy")
    review = f"reviews/plan-{n}.json"
    return "\n".join([
        f"# Plan approval round {k}",
        "",
        f"You approve or reject the plan of the feature in {fdir}. You did not write it.",
        "Read 0_specs.md, 1_plan.md, tasks/*/0_plan.md and adr/*.md of that folder.",
        "Check: every acceptance criterion is covered by a task and a test, risks and invariants are named,",
        "the task split is sound and each task is small enough. Do not edit any file except the review file.",
        "",
        "Give exactly one verdict:",
        "",
        "If the plan is good, run:",
        f"  {fl} away approve {fdir} --by {model} --token {token}",
        "",
        f"Otherwise write {review} as",
        '  {"files": [{"file": "1_plan.md", "annotations": "<your findings>"}], "submitted": "<ISO time>"}',
        "and run:",
        f"  {fl} away reject {fdir} --by {model} --token {token} --review {review}",
        "",
        "Run no other flowy command. Do not answer needs, do not start tasks. Then stop.",
    ]) + "\n"


def _notes_module():
    loader = importlib.machinery.SourceFileLoader("flowy_review_notes", os.path.join(BIN, "flowy-review-notes"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def _annotations(fdir, review):
    """The findings of a review file, checked as `flowy-review-notes` checks it (path reviews/plan-<n>.json of this
    feature, schema); None when it is not an acceptable file."""
    try:
        notes = _notes_module().annotations(fdir, review)
    except (OSError, ValueError, RuntimeError, AttributeError, TypeError, ImportError):
        return None
    return "\n".join(a for a in notes if a.strip()) or "no annotations"


def _plan_failed(fdir, st) -> bool:
    """Label and comment of the plan that failed the round limit; True when gh took them (or there is no target)."""
    rounds = (st.get("away_review") or {}).get("rounds") or []
    lines = [f"Plan not approved after {len(rounds)} away review rounds."]
    for r in rounds:
        lines.append(f"- round {r.get('n')}: {r.get('status')}" + (f" ({r['reason']})" if r.get("reason") else ""))
    last = next((r for r in reversed(rounds) if r.get("review")), None)
    if last:
        lines += ["", f"Open findings of {last['review']}:", _annotations(fdir, str(last["review"])) or "review file unreadable"]
    try:
        ok, why = flowy_labels.apply_label(fdir, st, "plan-failed", comment="\n".join(lines))
        if not ok:
            raise RuntimeError(why)
        return True
    except Exception as e:
        print(f"flowy away: plan-failed label: {e}", file=sys.stderr)
        return False


def _notify_limit(fdir, st):
    """Label and comment for a plan that reached the round limit, once: a marker file (never state.json) names the
    last round that was notified, so a failed gh call is retried by the next review and a success is not repeated."""
    rounds = (st.get("away_review") or {}).get("rounds") or []
    last = str((rounds[-1].get("session") if rounds else None) or "-")
    marker = pathlib.Path(fdir) / ".run" / "plan-failed.sent"
    try:
        if marker.read_text(encoding="utf-8").strip() == last:
            return
    except OSError:
        pass
    if _plan_failed(fdir, st):
        try:
            marker.parent.mkdir(exist_ok=True)
            marker.write_text(last + "\n", encoding="utf-8")
        except OSError as e:
            print(f"flowy away: plan-failed marker: {e}", file=sys.stderr)


def _approved_by_round(st, sid):
    """An approval resets the round list, so the record of this round is gone: read the approval itself."""
    pa = st.get("plan_approval") or {}
    return sid in (pa.get("review_sessions") or []) and pa.get("approver") not in (None, "", "developer")


def _round_of(st, sid):
    return next((r for r in (st.get("away_review") or {}).get("rounds") or [] if r.get("session") == sid), None)


def _preflight(fdir):
    """(state, None) when a round may start, else (None, why). Reads only: nothing is created."""
    if not fdir.is_dir():
        return None, f"not a feature folder: {fdir}"
    st = _read_state(fdir, tries=1)
    if st is None:
        return None, "state.json unreadable"
    if flowy_statefile.is_foreign(fdir):
        return None, flowy_statefile.adopt_line(fdir)
    ok, why = flowy_away.check("approve-plans", workspace_dir=fdir.resolve().parent.parent)
    if not ok:
        return None, why
    if flowy_engine.feature_engine(st) == "coordinator":
        return None, "the feature runs in a coordinator: the developer approves"
    need = next((x for x in st.get("needs") or [] if x.get("id") == "approve-plan"), None)
    if need is None or "answer" in need:
        return None, "no open unanswered approve-plan need"
    budget = st.get("budget_usd")
    if budget is not None:
        total, why = flowy_route.feature_cost(fdir)
        if why:
            return None, why
        if total >= budget:
            return None, f"the feature budget is spent ({total:.2f} of {budget} USD)"
    name, rules = flowy_route.route(fdir, flowy_away.active_grant())
    if name == "developer":
        return None, f"the plan routes to {flowy_route.refusal_text(name, rules)}: the developer approves"
    return st, None


def review(fdir) -> int:
    fdir = pathlib.Path(fdir)
    st, why = _preflight(fdir)
    if why:
        return _refuse(why)
    run = fdir / ".run"
    try:
        run.mkdir(exist_ok=True)
        lock = open(run / "away-review.lock", "a")
    except OSError as e:
        return _refuse(f"no lock: {e}")
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return _refuse("a round is running")
        return _review_locked(fdir)


def _fail_round(fdir, st, sid, reason):
    """Fail the open round of session `sid` and confirm it from state.json: (state, round); state None when unreadable."""
    rnd = _round_of(st, sid)
    for _ in range(3):
        if rnd is None or rnd.get("status") != "open":
            break
        _state(fdir, "approval-round", "fail", str(rnd.get("n")), reason)
        st = _read_state(fdir)
        if st is None:
            return None, None
        rnd = _round_of(st, sid)
    return st, rnd


def _review_locked(fdir) -> int:
    st, why = _preflight(fdir)  # again, under the lock
    if why:
        return _refuse(why)
    model = _model(fdir)
    if not model:
        return _refuse("the plan_approver model is not known (flowy ws agents.plan_approver.model)")
    for r in (st.get("away_review") or {}).get("rounds") or []:
        if r.get("status") == "open":
            st, left = _fail_round(fdir, st, r.get("session"), "stale")
            if st is None or (left or {}).get("status") == "open":
                return _refuse("a stale review round could not be closed")
    limit = flowy_approval.round_limit(fdir)
    if flowy_approval.failed_rounds(st) >= limit:
        _notify_limit(fdir, st)
        print("plan-failed")
        return 0
    token, sid = secrets.token_hex(16), str(uuid.uuid4())
    sha = flowy_approval.plan_sha(fdir)
    n = _next_review_number(fdir)
    r = _state(fdir, "approval-round", "open", "--token-hash", hashlib.sha256(token.encode()).hexdigest(),
               "--sha", sha, "--session", sid)
    if r.returncode != 0:
        return _refuse(r.stderr.strip() or r.stdout.strip() or "approval-round open failed")
    st = _read_state(fdir) or {}
    rnd = _round_of(st, sid) or {}
    k = rnd.get("n") or ((r.stdout or "").strip().splitlines() or ["0"])[-1]
    repo = st.get("repo")
    cwd = repo if repo and os.path.isdir(repo) else str(fdir)
    kind, rc = "exit", None
    try:  # from here the round is open: every failure ends it as a failed round
        brief = fdir / ".run" / f"away-brief-{k}.md"
        brief.write_text(_brief(fdir, k, n, model, token), encoding="utf-8")
        argv = [os.path.join(FL, "bin", "flowy-spawn"), "--headless", "--name", f"{fdir.name}#plan-approver-{k}",
                "--step", STEP, "--role", "plan_approver", "--session-id", sid, "--brief", str(brief), "--cwd", cwd,
                "--allow", f"Write({fdir}/reviews/plan-{n}.json)"]
        env = dict(os.environ, FLOWY_TASK_DIR=str(fdir))
        ws_name = flowy_config.feature_workspace(fdir)[0]
        if ws_name:  # the spawn resolves the role in this feature's workspace, not one it inherited
            env["FLOWY_WS"] = ws_name
        with open(fdir / ".run" / f"away-review-{k}.log", "ab") as log:
            kind, rc = run_spawn(argv, env, cwd, log, timeout=_timeout())
    except Exception as e:
        print(f"flowy away: round {k}: {e}", file=sys.stderr)
        kind, rc = "error", None
    if not flowy_approval.round_cost_recorded(fdir, sid):
        try:
            record_round_cost(fdir, sid, cwd)
        except Exception as e:
            print(f"flowy away: round {k}: cost not recorded: {e}", file=sys.stderr)
    return _finish(fdir, k, sid, kind, rc)


def _log_rejection(fdir, sid):
    """Append the decision line of this session's persisted rejection (taken from state once); a failure only warns."""
    try:
        r = _state(fdir, "approval-round", "take-decision", sid)
        d = json.loads((r.stdout or "null").strip().splitlines()[-1]) if r.returncode == 0 and r.stdout.strip() else None
        if not isinstance(d, dict):
            return
        rec = flowy_answers.plan_record("rejected", d.get("by"), d.get("plan_sha"), d.get("route"), d.get("rules"),
                                        flowy_answers.session_cost(fdir, [sid]))
        flowy_answers.append(fdir, rec)
    except Exception as e:  # a log failure never changes the round
        print(f"flowy: answers.jsonl not written: {e}", file=sys.stderr)


def _finish(fdir, k, sid, kind, rc) -> int:
    """Report the round from the persisted state; a round still open is failed first and confirmed."""
    reason = "timeout" if kind == "timeout" else "error" if kind == "error" else f"exit {rc}" if rc else "no verdict"
    st = _read_state(fdir)
    if st is None:
        return _refuse("state.json unreadable after the round")
    cur = _round_of(st, sid)
    if kind == "exit" and rc == 0 and cur and cur.get("status") == "open" and cur.get("staged"):
        # a clean end: only now the staged approval is recorded (state re-checks grant, revision and need)
        r = _state(fdir, "approval-round", "commit", str(cur.get("n")))
        if r.returncode != 0:
            print(f"flowy away: round {k}: approval not recorded: {(r.stderr or r.stdout).strip()}", file=sys.stderr)
            reason = "approval not recorded"
        elif (r.stderr or "").strip():  # the approval is saved; a failed mark is only reported
            print(r.stderr.strip(), file=sys.stderr)
        st = _read_state(fdir)
        if st is None:
            return _refuse("state.json unreadable after the round")
    st, rnd = _fail_round(fdir, st, sid, reason)
    if st is None:
        return _refuse("state.json unreadable after the round")
    if rnd is None or rnd.get("status") == "rejected":
        _log_rejection(fdir, sid)  # a rejection persisted in state is logged once, also after a reset
    if rnd is None:  # the round list was reset: an approval was recorded (by the approver, or meanwhile by someone else)
        if _approved_by_round(st, sid):
            print("approved")
            return 0
        return _refuse("the review round was superseded (the plan was approved or reset meanwhile): read the state")
    status = rnd.get("status")
    if status == "approved":
        print("approved")
        return 0
    if status not in ("rejected", "failed"):
        return _refuse(f"round {k} could not be closed")
    result = "failed"
    if status == "rejected":
        _log_rejection(fdir, sid)
    if status == "rejected" and rnd.get("review") and _annotations(fdir, str(rnd["review"])) is not None:
        result = f"notes {rnd['review']}"
    if flowy_approval.failed_rounds(st) >= flowy_approval.round_limit(fdir):
        _notify_limit(fdir, st)
        result = "plan-failed"
    print(result)
    return 0
