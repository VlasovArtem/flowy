#!/usr/bin/env python3
"""Claude Code hook: keeps the board state of a feature in step with the session. Best effort, no model calls.

  PostToolUse (Bash `git push` / `gh pr create`)  -> flowy-state <feature> sync
  SessionEnd                                      -> flowy-state <feature> stall-branch <branch>

The feature is the one with a task registered on the current branch of the hook's cwd (or of `git -C <dir>`).
The input command is only parsed, never executed. Always exits 0 with empty stdout (never blocks Claude Code).
Test overrides: FLOWY_HOOK_FLOWY, FLOWY_HOOK_STATE (executables), FLOWY_HOOK_TIMEOUT (seconds per child)."""
import json, os, pathlib, shlex, subprocess, sys

HERE = pathlib.Path(__file__).resolve().parent
OPS = {"&&", "||", ";", "|", "&", "\n"}
WRAPPERS = {"rtk", "command", "exec", "time", "nohup"}


def timeout():
    try:
        t = float(os.environ.get("FLOWY_HOOK_TIMEOUT", "20"))
        return t if 0 < t < 600 else 20.0
    except ValueError:
        return 20.0


def segments(command):
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    seg = []
    for tok in lex:
        if tok in OPS or (tok and set(tok) <= set("&|;")):
            if seg:
                yield seg
            seg = []
        else:
            seg.append(tok)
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
            if args == ["pr", "create"] and rest[1:3] == ["pr", "create"]:
                return cwd
        elif rest[0] == "git":
            target, j = cwd, 1
            while j < len(rest):
                a = rest[j]
                if a == "-C" and j + 1 < len(rest):
                    target = os.path.join(target, rest[j + 1])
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


def run(argv, cwd=None):
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout(), stdin=subprocess.DEVNULL)


def feature_dirs(cwd, branch):
    flowy = os.environ.get("FLOWY_HOOK_FLOWY") or str(HERE / "flowy")
    r = run([flowy, "ws", "features"], cwd=cwd)
    root = pathlib.Path(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None
    if not root or not root.is_dir():
        return []
    found = []
    for d in sorted(root.iterdir()):
        try:
            tasks = json.loads((d / "state.json").read_text()).get("tasks") or {}
        except (OSError, ValueError, AttributeError):
            continue
        if any(isinstance(t, dict) and t.get("branch") == branch for t in tasks.values()):
            found.append(d)
    return found


def handle(h):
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
    elif event != "SessionEnd":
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
            run([state, str(fdir), "sync"], cwd=cwd)
        else:
            extra = ["--session", os.environ["AGTERM_SESSION_ID"]] if os.environ.get("AGTERM_SESSION_ID") else []
            run([state, str(fdir), "stall-branch", branch, *extra], cwd=cwd)


try:
    payload = json.load(sys.stdin)
    if isinstance(payload, dict):
        handle(payload)
except Exception as e:
    print(f"flowy-state-hook: {e}", file=sys.stderr)
sys.exit(0)
