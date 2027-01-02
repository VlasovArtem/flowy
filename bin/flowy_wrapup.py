"""The model-free wrap-up of a feature whose tasks are all merged (docs/coordinator.md section 4, `wrapup`).

`python -I flowy_commands.py wrapup <feature dir> <signature> <attempt>` runs `main` here. Steps, in order: the cleanup
pass (only with `cleanup.auto`; a failure is a `cleanup:` line in the report, never a failed wrap-up), then
`feature-pr` (the feature PR is ready; features with a feature branch only), `cost` (`cost.md`), `report`
(`report.md` with the `templates:` line) and `commit` (the feature path alone in the workspace repo). A step that is
done is noted in `<feature dir>/.run/wrapup.json` for the signature, and a rerun skips it. Before the run and
before each step the state must still want this attempt (`flowy_commands.wrapup_current`); else it stops. The result is one
`wrapup` state-change input; the coordinator notifies from it. Standard library only."""
import json
import os
import pathlib
import subprocess
import sys

BIN = pathlib.Path(__file__).resolve().parent
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))

import flowy_commands  # noqa: E402
import flowy_inbox  # noqa: E402
import flowy_statefile  # noqa: E402

STEPS = ("feature-pr", "cost", "report", "commit")
REPORT = "report.md"
GIT_TIMEOUT = 60


class Deps:
    """The effects of the wrap-up; tests pass a fake."""

    def auto(self, fdir):
        import flowy_cleanup
        return flowy_cleanup.load_settings(fdir).auto

    def cleanup(self, fdir):
        return flowy_commands.cleanup_helper(fdir)

    def feature_pr(self, fdir):
        return flowy_commands.feature_pr(fdir)

    def run(self, argv, timeout, env=None, cwd=None):
        return flowy_commands.run_group([str(a) for a in argv], timeout, env=env, cwd=cwd)

    def now(self):
        return flowy_commands.now_iso()


def _marker(fdir):
    return pathlib.Path(fdir) / ".run" / "wrapup.json"


def _done_steps(fdir, signature):
    try:
        data = json.loads(_marker(fdir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(data, dict) and data.get("signature") == signature and isinstance(data.get("done"), list):
        return [s for s in data["done"] if s in STEPS]
    return []


def _mark(fdir, signature, done):
    path = _marker(fdir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"signature": signature, "done": done}) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _one_line(text):
    return " ".join(str(text).split())[:500]


def result_input(fdir, signature, attempt, ok, reason, report, now=None):
    """Write the `wrapup` state-change input of this attempt (one with the same id already there is fine)."""
    fdir = pathlib.Path(fdir)
    try:
        feature = flowy_statefile.load(fdir).get("feature") or fdir.name
    except (OSError, ValueError, AttributeError):
        feature = fdir.name
    data = {"op": "wrapup", "signature": signature, "attempt": attempt, "ok": bool(ok), "report": report}
    if not ok:
        data["reason"] = _one_line(reason)
    event = {"v": flowy_inbox.VERSION, "id": f"wrapup-{signature}-{attempt}", "type": "state-change", "feature": feature,
             "ts": now or flowy_commands.now_iso(), "data": data}
    try:
        flowy_inbox.write(fdir / "inbox", event)
    except flowy_inbox.InboxError:
        if not (fdir / "inbox").is_dir() or not any(flowy_inbox.id_of(n) == event["id"] for n in os.listdir(fdir / "inbox")):
            raise
    return event["id"]


def _step_feature_pr(fdir, state, deps):
    if not state.get("branch"):
        return
    try:
        line = _one_line(deps.feature_pr(fdir))
    except flowy_commands.PollError as exc:
        raise RuntimeError(_one_line(exc)) from None
    if line == "skip: the feature PR has nothing to do" or (line.startswith("FEATURE-PR-OK") and not line.endswith("draft")):
        return
    raise RuntimeError(line)


def _step_cost(fdir, state, deps):
    code, out, err = deps.run([sys.executable, "-I", BIN / "flowy-cost.py", "render", fdir], 120)
    if code != 0:
        raise RuntimeError(_one_line(((err or "").strip().splitlines() or (out or "").strip().splitlines() or [f"exit {code}"])[-1]))


def _step_report(fdir, state, deps, notes=()):
    code, out, err = deps.run([sys.executable, BIN / "flowy-templates", "offer", fdir], 60)
    if code != 0:
        raise RuntimeError(_one_line(((err or "").strip().splitlines() or [f"exit {code}"])[-1]))
    offers = [line.strip() for line in (out or "").splitlines() if line.strip()]
    tasks = state.get("tasks") or {}
    feature = state.get("feature") or pathlib.Path(fdir).name
    lines = [f"# {feature}: wrap-up", "", "| task | title | stage | PR |", "|---|---|---|---|"]
    for n in sorted(tasks, key=lambda k: (not str(k).isdigit(), int(k) if str(k).isdigit() else 0, str(k))):
        t = tasks[n] if isinstance(tasks[n], dict) else {}
        pr = f"#{t['pr']}" if t.get("pr") else ""
        lines.append(f"| {n} | {t.get('title', '')} | {t.get('stage', '')} | {pr} |")
    lines.append("")
    if state.get("pr"):
        lines.append(f"feature PR: #{state['pr']}")
    lines += ["cost: see cost.md", f"templates: {'; '.join(offers) or 'NONE'} (not saved: developer decides)"]
    lines += [f"cleanup: {note}" for note in notes]
    if state.get("branch"):
        lines.append("next: merge the feature PR, then `flowy-state <feature> release`")
    else:
        lines.append("next: `flowy-state <feature> release` after the task PRs are merged")
    (pathlib.Path(fdir) / REPORT).write_text("\n".join(lines) + "\n", encoding="utf-8")


def _step_commit(fdir, state, deps):
    fdir = pathlib.Path(fdir)
    repo, name = str(fdir.parent), fdir.name
    code, out, err = deps.run(["git", "-C", repo, "add", "-A", "--", name], GIT_TIMEOUT)
    if code != 0:
        raise RuntimeError(_one_line(((err or "").strip().splitlines() or [f"git add exit {code}"])[-1]))
    code, _, _ = deps.run(["git", "-C", repo, "diff", "--cached", "--quiet", "--", name], GIT_TIMEOUT)
    if code == 0:
        return  # nothing to commit
    feature = state.get("feature") or name
    code, out, err = deps.run(["git", "-C", repo, "commit", "-q", "-m", f"{feature}: wrap-up", "--", name], GIT_TIMEOUT)
    if code != 0:
        raise RuntimeError(_one_line(((err or "").strip().splitlines() or (out or "").strip().splitlines() or [f"git commit exit {code}"])[-1]))


def run(fdir, signature, attempt, deps=None):
    """Run the steps that are left, write the result input. Returns (ok, reason)."""
    deps = deps or Deps()
    fdir = pathlib.Path(fdir)
    notes = []
    try:
        state = flowy_statefile.load(fdir)
        current = not isinstance(state, dict) or flowy_commands.wrapup_current(state, signature, attempt)
    except (OSError, ValueError):
        current = True  # the steps below report an unreadable state
    if not current:  # a task was added, the feature ended or a newer attempt runs: no effect at all
        result_input(fdir, signature, attempt, False, "obsolete: the state no longer wants this attempt", "", now=deps.now())
        return False, "obsolete"
    try:
        if deps.auto(fdir):
            deps.cleanup(fdir)
    except flowy_commands.PollError as exc:
        notes.append(_one_line(exc))
    except Exception as exc:  # noqa: BLE001  (a cleanup that cannot run never fails the wrap-up)
        notes.append(f"{type(exc).__name__}: {_one_line(exc)}")
    ok, reason = True, ""
    try:
        state = flowy_statefile.load(fdir)
        if not isinstance(state, dict):
            raise ValueError("state.json is not an object")
        done = _done_steps(fdir, signature)
        table = {"feature-pr": _step_feature_pr, "cost": _step_cost,
                 "report": lambda d, s, dp: _step_report(d, s, dp, notes), "commit": _step_commit}
        for step in STEPS:
            if step in done:
                continue
            state = flowy_statefile.load(fdir)  # the coordinator may have moved on while a step ran
            if not isinstance(state, dict):
                raise ValueError("state.json is not an object")
            if not flowy_commands.wrapup_current(state, signature, attempt):
                ok, reason = False, f"{step}: obsolete, the state no longer wants attempt {attempt} of {signature}"
                break
            try:
                table[step](fdir, state, deps)
            except RuntimeError as exc:
                ok, reason = False, f"{step}: {exc}"
                break
            except subprocess.TimeoutExpired as exc:
                ok, reason = False, f"{step}: timed out after {exc.timeout:g}s"
                break
            except OSError as exc:
                ok, reason = False, f"{step}: {type(exc).__name__}: {_one_line(exc)}"
                break
            done.append(step)
            _mark(fdir, signature, done)
    except (OSError, ValueError) as exc:
        ok, reason = False, f"state: {_one_line(exc)}"
    result_input(fdir, signature, attempt, ok, reason, REPORT if ok else "", now=deps.now())
    return ok, reason


def main(argv):
    """`<feature dir> <signature> <attempt>`. Exit 0 when the result was written, 1 when it could not be."""
    try:
        ok, reason = run(argv[0], argv[1], int(argv[2]))
    except (OSError, flowy_inbox.InboxError, ValueError, IndexError) as exc:
        print(f"{flowy_commands.now_iso()} wrapup: cannot write the result: {_one_line(exc)}", file=sys.stderr)
        return 1
    print(f"{flowy_commands.now_iso()} wrapup: {'done' if ok else 'failed: ' + reason}")
    return 0
