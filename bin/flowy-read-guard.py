#!/usr/bin/env python3
"""PreToolUse hook on Read: in a repo with a flowy workspace, a session on one of the
`read_guard.models` (default: opus, sonnet) may not read more than `read_guard.max_lines` (default 300)
lines of a file in one call. It must read a slice or ask the locator agent.
Image files are not counted.
Never blocks on its own errors."""
import json, sys, os, pathlib, subprocess

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from flowy_launch import script_argv  # noqa: E402

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")
FLOWY = pathlib.Path(__file__).resolve().parent / "flowy"


def guard_config(cwd):
    """(limit, models) for the workspace of cwd, or None when cwd has no workspace."""
    r = subprocess.run([*script_argv(FLOWY), "ws", "dir"], cwd=cwd or None, capture_output=True, text=True, timeout=3)
    if r.returncode:
        return None
    y = pathlib.Path(r.stdout.strip()) / "flowy.yaml"
    q = subprocess.run(["yq", "-o=json", ".read_guard // {}", str(y)], capture_output=True, text=True, timeout=3)
    cfg = json.loads(q.stdout or "{}") or {}
    return int(cfg.get("max_lines", 300)), [m.lower() for m in cfg.get("models", ["opus", "sonnet"])]

def model_of(transcript):
    try:
        with open(transcript, "rb") as fh:
            fh.seek(0, 2); size = fh.tell(); fh.seek(max(0, size - 200_000))
            lines = fh.read().decode("utf-8", "replace").splitlines()
        for line in reversed(lines):
            if '"model"' in line:
                m = (json.loads(line).get("message") or {}).get("model")
                if m:
                    return m
    except Exception:
        pass
    return ""

def main(h):
    inp = h.get("tool_input") or {}
    path, limit = inp.get("file_path", ""), inp.get("limit")
    if path.lower().endswith(IMAGE_SUFFIXES):
        return
    cfg = guard_config(h.get("cwd"))
    if not cfg or cfg[0] <= 0:
        return
    LIMIT, models = cfg
    if limit and int(limit) <= LIMIT:
        return
    m = model_of(h.get("transcript_path", "")).lower()
    if not any(x in m for x in models):
        return
    with open(path, "rb") as fh:
        n = sum(1 for _ in fh)
    if n > LIMIT:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": f"{path} has {n} lines (> {LIMIT}). Read at most a {LIMIT}-line slice: "
                "find the range with grep -n and Read with offset/limit, or ask the locator agent a precise question."}}))


if __name__ == "__main__":
    try:
        main(json.load(sys.stdin))
    except Exception:
        pass
    sys.exit(0)
