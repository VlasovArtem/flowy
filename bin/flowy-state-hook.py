#!/usr/bin/env python3
"""Claude Code hook: keeps the board state of a feature in step with the session. Best effort, no model calls.

  PostToolUse (Bash `git push` / `flowy gh pr create` / legacy `gh pr create`)  -> flowy-state <feature> sync
  SessionEnd                                      -> flowy-state <feature> stall-branch <branch>

The feature is the one with a task registered on the current branch of the hook's cwd (or of `git -C <dir>`).
The input command is only parsed, never executed. Always exits 0 with empty stdout and stderr (never blocks Claude Code).
Limitation: sync only reconciles PRs already recorded on the task (`flowy-task-step ship` records the number); `gh pr create` run by hand does not discover the PR.
A coordinator feature (`engine: coordinator`) gets the same sync: flowy-state queues it as an input, starts the coordinator
when none runs and waits only 2 s for the outcome (the input stays queued after that).
Env FLOWY_STATE_HOOK=off turns it into a no-op (set for helper `claude -p` sessions). SessionEnd reasons clear/resume are ignored.
Test overrides: FLOWY_HOOK_FLOWY, FLOWY_HOOK_STATE (executables), FLOWY_HOOK_TIMEOUT (seconds per child)."""
import json, os, pathlib, shlex, subprocess, sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from flowy_launch import script_argv  # noqa: E402
import flowy_engine  # noqa: E402
import flowy_statefile  # noqa: E402
OPS = {"&&", "||", ";", "|", "&", "\n"}
WRAPPERS = {"rtk", "command", "exec", "time", "nohup"}
COORDINATOR_WAIT = "2"  # seconds flowy-state waits for the coordinator's outcome of a sync (it queues the input anyway)


def timeout():
    try:
        t = float(os.environ.get("FLOWY_HOOK_TIMEOUT", "20"))
        return t if 0 < t < 600 else 20.0
    except ValueError:
        return 20.0


def unquote(tok):
    try:
        return "".join(shlex.split(tok)) if tok[:1] in "'\"" else tok
    except ValueError:
        return tok


def segments(command):
    """Command segments split on unquoted operators and newlines; quoted text stays an argument."""
    lex = shlex.shlex(command, posix=False, punctuation_chars=";&|\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    seg = []
    for tok in lex:
        if tok in OPS or (tok and set(tok) <= set("&|;\n")):
            if seg:
                yield seg
            seg = []
        else:
            seg.append(unquote(tok))
    if seg:
        yield seg


def qualifying_dir(command, cwd):
    """Directory a `git push` / `gh pr create` in `command` acts on, or None."""
    try:
        segs = list(segments(command))
    except ValueError:
        return None
    for seg in segs:
        i = 0
        while i < len(seg) and ("=" in seg[i].split("/")[0] and not seg[i].startswith("-") or seg[i] in WRAPPERS):
            i += 1
        rest = seg[i:]
        if not rest:
            continue
        if rest[0] == "gh":
            args = [a for a in rest[1:] if not a.startswith("-")][:2]
            if args == ["pr", "create"]:
                return cwd
        elif os.path.basename(rest[0]) == "flowy" and len(rest) > 1 and rest[1] == "gh":
            args, j = [], 2
            while j < len(rest) and len(args) < 2:
                if rest[j] == "--task-dir":
                    j += 2
                    continue
                if not rest[j].startswith("-"):
                    args.append(rest[j])
                j += 1
            if args == ["pr", "create"]:
                return cwd
        elif rest[0] == "git":
            target, j = cwd, 1
            while j < len(rest):
                a = rest[j]
                if a == "-C" and j + 1 < len(rest):
                    target = os.path.join(target, os.path.expanduser(rest[j + 1]))
                    j += 2
                elif a == "-c" and j + 1 < len(rest):
                    j += 2
                elif a.startswith("-"):
                    j += 1
                else:
                    break
            if j < len(rest) and rest[j] == "push":
                return target
    return None


def run(argv, cwd=None, env=None):
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout(), stdin=subprocess.DEVNULL,
                          env=env)


def feature_dirs(cwd, branch):
    flowy = os.environ.get("FLOWY_HOOK_FLOWY") or str(HERE / "flowy")
    r = run([*script_argv(flowy), "ws", "features"], cwd=cwd)
    root = pathlib.Path(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None
    if not root or not root.is_dir():
        return []
    found = []
    for d in sorted(root.iterdir()):
        try:
            tasks = flowy_statefile.load(d, repo=False).get("tasks") or {}
            if any(isinstance(t, dict) and t.get("branch") == branch for t in tasks.values()):
                found.append(d)
        except (OSError, ValueError, AttributeError):
            continue
    return found


def coordinator_feature(fdir):
    """Whether the feature's state.json says `engine: coordinator`."""
    try:
        return flowy_engine.feature_engine(flowy_statefile.load(fdir, repo=False)) == "coordinator"
    except (OSError, ValueError, AttributeError):
        return False


def headless_paused_or_done(cwd):
    task_dir = os.environ.get("FLOWY_TASK_DIR")
    if not task_dir:
        return False
    run_dir = pathlib.Path(cwd) / task_dir / ".run"
    for name in ("questions.md", "status"):
        try:
            if (run_dir / name).read_text(errors="replace").strip():
                return True
        except (OSError, UnicodeError):
            continue
    return False


def handle(h):
    if os.environ.get("FLOWY_STATE_HOOK") == "off":
        return
    event, cwd = h.get("hook_event_name"), h.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return
    if event == "PostToolUse":
        cmd = (h.get("tool_input") or {}).get("command")
        if h.get("tool_name") != "Bash" or not isinstance(cmd, str):
            return
        cwd = qualifying_dir(cmd, cwd)
        if not cwd:
            return
    elif event != "SessionEnd" or h.get("reason") in ("clear", "resume"):
        return
    if event == "SessionEnd" and headless_paused_or_done(cwd):
        return
    if not os.path.isdir(cwd):
        return
    b = run(["git", "symbolic-ref", "--short", "-q", "HEAD"], cwd=cwd)
    branch = b.stdout.strip()
    if b.returncode != 0 or not branch:
        return
    state = os.environ.get("FLOWY_HOOK_STATE") or str(HERE / "flowy-state")
    for fdir in feature_dirs(cwd, branch):
        if event == "PostToolUse":
            # the hook has a short budget: leave the feature PR to the board's and the orchestrator's sync
            env = {**os.environ, "FLOWY_SYNC_NO_FEATURE_PR": "1"}
            if coordinator_feature(fdir):  # sync is an input there (flowy-state starts the coordinator): no 30 s wait
                env["FLOWY_STATE_WAIT"] = COORDINATOR_WAIT
            run([*script_argv(state), str(fdir), "sync"], cwd=cwd, env=env)
        else:
            extra = ["--session", os.environ["AGTERM_SESSION_ID"]] if os.environ.get("AGTERM_SESSION_ID") else []
            # SessionEnd must stay quick: wait at most ~2s for the state lock, then give up silently
            run([*script_argv(state), str(fdir), "stall-branch", branch, *extra], cwd=cwd,
                env={**os.environ, "FLOWY_STATE_LOCK_TIMEOUT": "2"})


try:
    payload = json.load(sys.stdin)
    if isinstance(payload, dict):
        handle(payload)
except Exception:
    pass  # best effort: stderr stays empty on every failure path
sys.exit(0)
