"""Inputs of the scheduling rules (ADR 0040): the workspace config (runs `flowy`) and the task graph (files only).

`flowy-state claim-next` reads the config before it takes the state lock and the graph under it, from the state it
plans on. Callers: `flowy-state claim-next` and `claim-refuse`, `flowy tick --task` (the runner, the cap and
`live_models`, the live model coordinators that count against the cap), and `tui/headless.py` (the board's `queued`
and `waits` texts).
"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

import flowy_events
import flowy_schedule
from flowy_launch import script_argv

BIN = pathlib.Path(__file__).resolve().parent
PENDING_SECONDS = 120  # a plan-only marker reading `pending` counts this long
CLAIM_STAGES = ("todo", "implementation", "ai-review")  # a model coordinator runs in these stages


class InputError(Exception):
    """An input that cannot be read: the reason is for the user."""


IN_PROCESS = True  # False: every answer comes from a `flowy` process (the unit tests' fakes answer that way)
# FLOWY_CONFIG_PROCESS=1 does the same for a process whose `flowy` is a fake (tests only)
CONFIG_KEYS = frozenset((  # the keys `flowy ws` hands to flowy_config.py (bin/flowy); any other key needs the script
    "engine", "runtime", "cleanup.delete_worktree", "cleanup.delete_local_branch", "cleanup.delete_remote_branch",
    "cleanup.auto", "cleanup.interval_minutes", "planning.max_parallel_tasks", "planning.approval_rounds", "limits.new_tests_per_task",
    "limits.slow_tests_per_task", "board.stale_after", "tick.max_fixes", "tick.companion_layout", "tick.ci"))


def _workspace(fdir):
    """(name, None): the registered name of the feature's workspace, None when it has none. A workspace whose name is
    invalid or duplicated is an InputError with the registry's reason: no entry is ever handed on as a name."""
    import flowy_config

    try:
        return flowy_config.feature_workspace(fdir)[0], None
    except flowy_config.ConfigError as err:
        raise InputError(str(err)) from None


def _config_get(workspace, key):
    """`FLOWY_CONFIG_WS=<workspace> flowy_config.py get <key>` in this process: (returncode, stdout, stderr).

    The same code the `flowy` script runs, without the bash and Python start it costs each time (~50 ms)."""
    import contextlib
    import io
    import flowy_config
    out, err = io.StringIO(), io.StringIO()
    saved = os.environ.get("FLOWY_CONFIG_WS")
    os.environ["FLOWY_CONFIG_WS"] = workspace or ""
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = flowy_config.main(["get", key] if workspace else ["get", "--global", key])
    finally:
        if saved is None:
            os.environ.pop("FLOWY_CONFIG_WS", None)
        else:
            os.environ["FLOWY_CONFIG_WS"] = saved
    return code, out.getvalue(), err.getvalue()


def _runtime(workspace):
    """`flowy runtime` in this process (the rules of bin/flowy): (returncode, stdout, stderr)."""
    import flowy_config
    want = os.environ.get("FLOWY_RUNTIME", "")
    if not want:
        found = workspace in flowy_config.workspaces()
        code, out, err = _config_get(workspace if found else "", "runtime")  # no workspace: the global setting
        if code:
            return 1, "", err
        want = out.strip()
    inside = shutil.which("agtermctl") is not None and os.environ.get("AGTERM_ENABLED") == "1"
    want = want or "auto"
    if want == "harness":
        return 0, "harness\n", ""
    if want == "agterm":
        if not inside:
            return 2, "", "flowy: runtime is agterm but agtermctl is missing or this shell is not inside agterm\n"
        return 0, "agterm\n", ""
    if want == "auto":
        return 0, ("agterm\n" if inside else "harness\n"), ""
    return 2, "", f"flowy: invalid runtime '{want}' (auto | agterm | harness)\n"


def _flowy(fdir, *args):
    """`flowy ws <key>` or `flowy runtime` for the workspace the feature belongs to; else the `flowy` next to this
    script, run as a process."""
    try:
        workspace, broken = _workspace(fdir)
    except InputError as err:  # an invalid or duplicated name: the answer of the script, which refuses it too
        if args == ("runtime",) and IN_PROCESS and os.environ.get("FLOWY_CONFIG_PROCESS") != "1":
            code, out, msg = _runtime(None)  # as the script: a workspace it cannot find has the global runtime
            return subprocess.CompletedProcess(args, code, out, msg)
        return subprocess.CompletedProcess(args, 2, "", f"flowy: {err}\n")
    import flowy_config
    in_process = (workspace is not None and IN_PROCESS and os.environ.get("FLOWY_CONFIG_PROCESS") != "1"
                  and flowy_config.WSROOT == BIN.parent / "workspaces")  # the config of the engine that asks
    if in_process and args[:1] == ("ws",) and len(args) == 2 and args[1] in CONFIG_KEYS:
        if workspace not in flowy_config.workspaces():
            return subprocess.CompletedProcess(args, 2, "", f"flowy: no workspace {workspace}\n")
        code, out, err = _config_get(workspace, args[1])
        return subprocess.CompletedProcess(args, code, out, err)
    if in_process and args == ("runtime",):
        code, out, err = _runtime(workspace)
        return subprocess.CompletedProcess(args, code, out, err)
    env = dict(os.environ)
    if workspace or broken:
        env["FLOWY_WS"] = workspace or broken
    return subprocess.run([*script_argv(BIN / "flowy"), *args], capture_output=True, text=True, env=env)


_WARNING = "is deprecated, use engine"
_warned = False
_FAKE_MISSING = re.compile(r"(flowy: )?engine not set( in \S+)?")


def forward_warning(stderr):
    """Write the deprecation line of `flowy ws` to our stderr, once per process (shared by every reader);
    returns the rest of stderr without that line."""
    global _warned
    rest = []
    for line in (stderr or "").splitlines():
        if _WARNING in line:
            if not _warned:
                _warned = True
                print(line.strip(), file=sys.stderr)
        else:
            rest.append(line)
    return "\n".join(rest)


def _missing(key, rest):
    if key == "tick.max_fixes":
        return False
    if key == "engine":  # only the fakes of the tests answer so; a real validation error quotes the value
        return bool(_FAKE_MISSING.fullmatch(rest.strip()))
    return f"{key} not set" in rest


def _setting(fdir, key):
    """`flowy ws <key>` stripped; None when the key is not set; InputError when flowy cannot answer.

    `tick.max_fixes` maps a missing key to 3 itself, so any nonzero exit for it is an error."""
    result = _flowy(fdir, "ws", key)
    rest = forward_warning(result.stderr)
    if not result.returncode:
        return result.stdout.strip()
    if _missing(key, rest):
        return None
    raise InputError(f"{key}: {flowy_events.one_line(rest) or f'exit {result.returncode}'}")


def runner(fdir):
    """engine setting of the feature's workspace (`model` when not set): the engine of a new feature only; an existing
    feature's engine comes from flowy_engine."""
    return _setting(fdir, "engine") or "model"


def max_fixes(fdir):
    """tick.max_fixes of the feature's workspace: an integer 1 to 10 (3 when not set); InputError otherwise."""
    value = _setting(fdir, "tick.max_fixes")
    if value is None:
        return 3
    try:
        n = int(value)
    except ValueError:
        raise InputError(f"invalid tick.max_fixes '{value}' (integer 1 to 10)") from None
    if not 1 <= n <= 10:
        raise InputError(f"invalid tick.max_fixes '{value}' (integer 1 to 10)")
    return n


def runtime(fdir):
    """`flowy runtime` stripped; `harness` on any error."""
    result = _flowy(fdir, "runtime")
    return result.stdout.strip() if not result.returncode else "harness"


def ci_enabled(fdir):
    """tick.ci of the feature's workspace as a bool (True when not set); InputError otherwise."""
    value = _setting(fdir, "tick.ci")
    if value is None or value == "true":
        return True
    if value == "false":
        return False
    raise InputError(f"invalid tick.ci '{value}' (true | false)")


def companion_layout(fdir):
    """tick.companion_layout of the feature's workspace: `standard` or `tui`; `standard` when not set.
    InputError (the reason) when `flowy ws` rejects the value or fails: the caller logs it and uses `standard`."""
    value = _setting(fdir, "tick.companion_layout")
    if value is None:
        return "standard"
    if value not in ("standard", "tui"):
        raise InputError(f"tick.companion_layout: invalid value '{value}'")
    return value


def cap(fdir):
    """The effective cap: 1 unless the runtime is agterm (any error of `flowy runtime` is `harness`), else
    planning.max_parallel_tasks. An invalid value raises ValueError; a `flowy ws` that fails raises InputError."""
    kind = runtime(fdir)
    value = _setting(fdir, flowy_schedule.CAP_KEY)
    if value is not None and re.fullmatch(r"-?\d+", value):
        value = int(value)
    return flowy_schedule.parse_cap(value, kind)


def graph(fdir, state, plan=None):
    """(order, deps): the task numbers in plan order (the Tasks table first, then the rest) and {n: [n]}.

    Dependencies are those of the board: `depends` of the task in state, else 1_plan.md (`plan`: its text, read by the
    caller; else it is read here and an unreadable file counts as empty)."""
    sys.path.append(str(BIN.parent / "tui"))
    import board_model
    if plan is None:
        try:
            plan = (pathlib.Path(fdir) / "1_plan.md").read_text(encoding="utf-8")
        except (OSError, ValueError):
            plan = ""
    tasks = state.get("tasks") or {}
    keys = [k for k in board_model.plan_tasks(plan) if k in tasks]
    keys += [k for k in sorted(tasks, key=board_model.task_order) if k not in keys]
    info = board_model.task_graph(state, plan)["tasks"]
    order = [int(k) for k in keys if str(k).isdigit()]
    deps = {int(k): [int(d) for d in info.get(k, {}).get("deps", []) if str(d).isdigit()]
            for k in keys if str(k).isdigit()}
    return order, deps


def fetch_live_sessions():
    """{upper-cased session id or conversation alias: (agterm session id, window id)} of the live agterm sessions,
    or None when liveness is unknown (not in agterm, agtermctl fails)."""
    if not shutil.which("agtermctl") or not (os.environ.get("AGTERM_ENABLED") == "1" or os.environ.get("AGTERM_SOCKET")):
        return None
    sock = ["--socket", os.environ["AGTERM_SOCKET"]] if os.environ.get("AGTERM_SOCKET") else []

    def ctl(*a):
        out = subprocess.run(["agtermctl", *a, "--json", *sock], capture_output=True, text=True, timeout=5)
        if out.returncode != 0:
            raise ValueError("agtermctl failed")
        return json.loads(out.stdout)

    try:
        wl = ctl("window", "list") or {}
        windows = [w["id"] for w in (wl.get("result") or {}).get("windows", []) if w.get("open")] or [None]
        live, aliases = {}, {}
        for wid in windows:
            t = ctl("tree", *(["--window", wid] if wid else [])) or {}
            for ws in ((t.get("result") or {}).get("tree") or {}).get("workspaces", []):
                for s in ws.get("sessions", []):
                    fg = s.get("foreground") or []
                    if s.get("commandWait") and not fg:
                        continue  # `session new --wait` keeps a session after its command exited
                    live[s["id"].upper()] = (s["id"], wid)
                    for i, tok in enumerate(fg):
                        if tok in ("--resume", "-r", "--session-id") and i + 1 < len(fg):
                            aliases[fg[i + 1].upper()] = (s["id"], wid)
        return {**aliases, **live}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired):
        return None


def live_planners(fdir, live):
    """{rid: session} of the plan-only sessions of the feature that count as live (read-only, files only).

    A marker `<fdir>/.run/plan-<rid>.session` reading `pending` counts while it is under PENDING_SECONDS old (session
    "pending"). One naming a session or an address (`<sid>` the board writes, `<sid>:<pane>` of `request add-task
    --planner`) counts when `live` is None (unknown) or has the session (upper-cased); that session is returned. An
    unreadable marker counts (session None). `live` is `fetch_live_sessions()`; keep in step with `_planner_running`
    of tui/agterm.py."""
    found = {}
    for marker in sorted((pathlib.Path(fdir) / ".run").glob("plan-*.session")):
        rid = marker.name[len("plan-"):-len(".session")]
        try:
            text = marker.read_text(encoding="utf-8").strip()
            age = time.time() - marker.stat().st_mtime
        except (OSError, ValueError):
            found[rid] = None
            continue
        if text == "pending":
            if age < PENDING_SECONDS:
                found[rid] = "pending"
            continue
        sid = text.split(":")[0].upper()
        if live is None or sid in live:
            found[rid] = sid
    return found


def coordinator_running(fdir, n, session, live):
    """The task's recorded session is live, or its headless coordinator.pid names a live process."""
    if live is not None and session and str(session).upper() in live:
        return True
    try:
        pid = int((pathlib.Path(fdir) / "tasks" / str(n) / ".run" / "coordinator.pid").read_text().strip())
        if pid <= 0:
            return False
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError, ValueError):
        return False
    return True


def live_models(fdir, tasks, runner):
    """The numbers of the model tasks that are at work (for `flowy_schedule.running`).

    agtermctl runs only when a model task has a recorded session in a CLAIM_STAGES stage (AC-18); unknown liveness
    of such a session counts as running, as in sync: it may be at work."""
    models = {n: t for n, t in tasks.items()
              if not flowy_schedule.is_tick_task(t, runner) and t.get("stage") not in flowy_schedule.TERMINAL}
    recorded = {n for n, t in models.items() if t.get("session") and t.get("stage") in CLAIM_STAGES}
    sessions = fetch_live_sessions() if recorded else None
    return {int(n) if n.isdigit() else n for n, t in models.items()
            if coordinator_running(fdir, n, t.get("session"), sessions) or (sessions is None and n in recorded)}
