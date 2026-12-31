"""`flowy away review <F>`: one plan approval round by a plan_approver session (ADR 0073).

Prints the last line `approved`, `notes <path>`, `failed`, `plan-failed` or `refused: <why>`. Every round that
opens ends approved, rejected or failed; the approval itself is written by `flowy-state approve` (it checks the grant).
"""
import fcntl
import hashlib
import importlib.util
import json
import os
import pathlib
import secrets
import signal
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flowy_approval  # noqa: E402
import flowy_agents  # noqa: E402
import flowy_away  # noqa: E402
import flowy_config  # noqa: E402
import flowy_labels  # noqa: E402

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
    """Run argv in its own process group, `log` is an open file; ("exit", rc) or ("timeout", None)."""
    p = subprocess.Popen(argv, env=env, cwd=cwd, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)

    def kill(sig):
        try:
            os.killpg(p.pid, sig)
        except ProcessLookupError:
            pass

    try:
        return "exit", p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        pass
    kill(signal.SIGTERM)  # the Stop hook of the session records its cost
    try:
        p.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        kill(signal.SIGKILL)
        p.wait()
    return "timeout", None


def record_round_cost(fdir, session, cwd) -> bool:
    """Record the cost of the round's session from its transcript when no hook did; False when it could not."""
    import flowy_cost_explain
    transcript = flowy_cost_explain._transcript(session)
    if not transcript:
        print(f"flowy away: round {session}: no transcript, cost not recorded", file=sys.stderr)
        return False
    env = dict(os.environ, FLOWY_TASK_DIR=str(fdir), FLOWY_STEP=STEP)
    payload = {"transcript_path": transcript, "session_id": session, "cwd": str(cwd), "hook_event_name": "away-review"}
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


def _feature_cost(fdir):
    """(total usd, None) or (None, why): every cost file must parse, else the cost is unreadable."""
    root = pathlib.Path(fdir)
    try:
        if (root / "cost").exists():
            os.listdir(root / "cost")
        for path in sorted([*root.glob("cost/*.json"), *root.glob("tasks/*/cost/*.json")]):
            if not isinstance(json.loads(path.read_text(encoding="utf-8")), dict):
                return None, f"{path.relative_to(root)} is not an object"
        spec = importlib.util.spec_from_file_location("flowy_cost_script", os.path.join(BIN, "flowy-cost.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        total = module.summarize(root)["total"]
        if type(total) not in (int, float):
            raise ValueError(f"total {total!r}")
        return total, None
    except Exception as e:
        return None, f"the feature cost is unreadable: {type(e).__name__}: {e}"


def _show(fdir):
    r = _state(fdir, "approval-round", "show")
    try:
        data = json.loads(r.stdout) if r.returncode == 0 else {}
    except ValueError:
        data = {}
    return data.get("rounds") or [] if isinstance(data, dict) else []


def _model(fdir):
    """The model of the plan_approver role (workspace over global; Opus when unset), as `flowy ws agents.plan_approver.model`."""
    try:
        ws_dir = flowy_config.feature_workspace(fdir)[1]
        ws_file = ws_dir / "flowy.yaml" if ws_dir else None
        ws_agents = None
        if ws_file is not None and ws_file.exists() and "agents" in ws_file.read_text(encoding="utf-8"):
            ws_agents = flowy_config._read(ws_file).get("agents")
        global_roles = flowy_agents.load_agents(flowy_agents.agents_path(pathlib.Path.home()))
        roles = flowy_agents.effective_roles(ws_agents or {}, global_roles)
        model = (roles.get("plan_approver") or {}).get("model")
    except Exception as e:  # the config cannot be read here: the role's default names the approver
        print(f"flowy away: plan_approver model from the default: {e}", file=sys.stderr)
        model = flowy_agents.DEFAULT_AGENTS["plan_approver"][1]
    return model if isinstance(model, str) and model and len(model.split()) == 1 else None


def _next_review_number(fdir):
    nums = [int(p.stem.split("-")[1]) for p in (pathlib.Path(fdir) / "reviews").glob("plan-*.json")
            if p.stem.split("-")[1].isdigit()]
    return max(nums, default=0) + 1


def _brief(fdir, k, n, model, token):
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


def _annotations(fdir, review):
    try:
        data = json.loads((pathlib.Path(fdir) / review).read_text(encoding="utf-8"))
        notes = [f["annotations"] for f in data["files"] if f.get("annotations", "").strip()]
        return "\n".join(notes) or "no annotations"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "review file unreadable"


def _plan_failed(fdir, rounds):
    lines = [f"Plan not approved after {len(rounds)} away review rounds."]
    for r in rounds:
        lines.append(f"- round {r.get('n')}: {r.get('status')}" + (f" ({r['reason']})" if r.get("reason") else ""))
    last = next((r for r in reversed(rounds) if r.get("review")), None)
    if last:
        lines += ["", f"Open findings of {last['review']}:", _annotations(fdir, last["review"])]
    try:
        st = json.loads((pathlib.Path(fdir) / "state.json").read_text(encoding="utf-8"))
        ok, why = flowy_labels.apply_label(fdir, st, "plan-failed", comment="\n".join(lines))
        if not ok:
            raise RuntimeError(why)
    except Exception as e:
        print(f"flowy away: plan-failed label: {e}", file=sys.stderr)


def _approved_by_round(fdir, sid):
    """An approval resets the round list, so the record of this round is gone: read the approval itself."""
    try:
        st = json.loads((fdir / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    pa = st.get("plan_approval") or {}
    return sid in (pa.get("review_sessions") or []) and pa.get("approver") not in (None, "", "developer")


def review(fdir) -> int:
    fdir = pathlib.Path(fdir)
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


def _review_locked(fdir) -> int:
    try:
        st = json.loads((fdir / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return _refuse(f"state.json unreadable: {e}")
    ok, why = flowy_away.check("approve-plans", workspace_dir=fdir.resolve().parent.parent)
    if not ok:
        return _refuse(why)
    if st.get("engine") == "coordinator":
        return _refuse("the feature runs in a coordinator: the developer approves")
    need = next((x for x in st.get("needs") or [] if x.get("id") == "approve-plan"), None)
    if need is None or "answer" in need:
        return _refuse("no open unanswered approve-plan need")
    budget = st.get("budget_usd")
    if budget is not None:
        total, why = _feature_cost(fdir)
        if why:
            return _refuse(why)
        if total >= budget:
            return _refuse(f"the feature budget is spent ({total:.2f} of {budget} USD)")
    model = _model(fdir)
    if not model:
        return _refuse("the plan_approver model is not known (flowy ws agents.plan_approver.model)")
    for r in (st.get("away_review") or {}).get("rounds") or []:
        if r.get("status") == "open":
            _state(fdir, "approval-round", "fail", str(r.get("n")), "stale")
    st = json.loads((fdir / "state.json").read_text(encoding="utf-8"))
    done = flowy_approval.failed_rounds(st)
    limit = flowy_approval.round_limit(fdir)
    if done >= limit:
        print("plan-failed")
        return 0
    token, sid = secrets.token_hex(16), str(uuid.uuid4())
    sha = flowy_approval.plan_sha(fdir)
    n = _next_review_number(fdir)
    r = _state(fdir, "approval-round", "open", "--token-hash", hashlib.sha256(token.encode()).hexdigest(),
               "--sha", sha, "--session", sid)
    if r.returncode != 0:
        return _refuse(r.stderr.strip() or r.stdout.strip() or "approval-round open failed")
    k = (r.stdout or "").strip().splitlines()[-1] if (r.stdout or "").strip() else str(len(_show(fdir)))
    brief = fdir / ".run" / f"away-brief-{k}.md"
    brief.write_text(_brief(fdir, k, n, model, token), encoding="utf-8")
    repo = st.get("repo")
    cwd = repo if repo and os.path.isdir(repo) else str(fdir)
    argv = [os.path.join(FL, "bin", "flowy-spawn"), "--headless", "--name", f"{fdir.name}#plan-approver-{k}",
            "--step", STEP, "--role", "plan_approver", "--session-id", sid, "--brief", str(brief), "--cwd", cwd,
            "--allow", f"Write({fdir}/reviews/plan-{n}.json)"]
    env = dict(os.environ, FLOWY_TASK_DIR=str(fdir))
    kind, rc = "exit", None
    try:
        with open(fdir / ".run" / f"away-review-{k}.log", "ab") as log:
            kind, rc = run_spawn(argv, env, cwd, log, timeout=_timeout())
    except Exception as e:
        print(f"flowy away: round {k}: {e}", file=sys.stderr)
        kind, rc = "exit", -1
    if not flowy_approval.round_cost_recorded(fdir, sid):
        try:
            record_round_cost(fdir, sid, cwd)
        except Exception as e:
            print(f"flowy away: round {k}: cost not recorded: {e}", file=sys.stderr)
    rounds = _show(fdir)
    rnd = next((x for x in rounds if str(x.get("n")) == str(k)), None) or {}
    if not rnd and _approved_by_round(fdir, sid):
        print("approved")
        return 0
    if rnd.get("status") == "open":
        reason = "timeout" if kind == "timeout" else (f"exit {rc}" if rc else "no verdict")
        _state(fdir, "approval-round", "fail", str(k), reason)
        rounds = _show(fdir)
        rnd = next((x for x in rounds if str(x.get("n")) == str(k)), None) or {}
    status = rnd.get("status")
    if status == "approved":
        print("approved")
        return 0
    result = f"notes {rnd.get('review')}" if status == "rejected" and rnd.get("review") else "failed"
    if done + 1 >= limit:
        _plan_failed(fdir, rounds)
        result = "plan-failed"
    print(result)
    return 0
