#!/usr/bin/env python3
"""Stop hook: blocks the end of a turn while the session's bound feature (FLOWY-BIND line in the
transcript) has an open polled need and no `flowy-state <dir> wait` process runs. Allows when
`stop_hook_active` is set (loop guard). On its own errors it prints one line to stderr and still
exits 0 with empty stdout."""
import glob, json, os, re, subprocess, sys

BIND = re.compile(r"FLOWY-BIND=(\S+) step=([\w-]+)")


def strings(o):
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for v in o.values():
            yield from strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from strings(v)


def bound_dir(path):
    found = None
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if "FLOWY-BIND=" not in line or "tool_result" not in line:
                continue
            try:
                texts = list(strings(json.loads(line)))
            except Exception:
                texts = [line]
            for t in texts:
                for m in BIND.finditer(t):
                    found = m.group(1)
    return found


try:
    if os.path.exists(os.path.expanduser("~/.config/flowy/away.json")):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import flowy_away
        flowy_away.sweep()
except Exception as e:
    print(f"flowy-stop-guard: away sweep failed: {e}", file=sys.stderr)

try:
    h = json.load(sys.stdin)
    if not isinstance(h, dict) or h.get("stop_hook_active"):
        sys.exit(0)
    d = bound_dir(h.get("transcript_path") or "")
    if not d:
        sys.exit(0)
    if not os.path.isabs(d):
        d = os.path.join(h.get("cwd") or os.getcwd(), d)
    d = d.rstrip("/") or d
    with open(os.path.join(d, "state.json"), encoding="utf-8") as fh:
        st = json.load(fh)
    me = (os.environ.get("AGTERM_SESSION_ID") or "").lower()
    polled = []
    for n in (st.get("needs") if isinstance(st, dict) else None) or []:
        if not isinstance(n, dict) or n.get("poll") is not True:
            continue
        to = str(n.get("to") or "").split(":")[0].lower()
        if me and to and to != me:
            continue
        polled.append(str(n.get("id")))
    if not polled:
        sys.exit(0)
    ps = os.environ.get("FLOWY_STOP_PS")
    if ps is None:
        ps = subprocess.run(["ps", "-axo", "command"], capture_output=True, text=True, timeout=5).stdout
    if any("flowy-state" in l and d in l and " wait" in l for l in ps.splitlines()):
        sys.exit(0)
    cmd = "wait --any --timeout 0"
    if me:  # a live plan-only session of this feature is left out of `wait --any`: it waits for the id
        try:
            for marker in glob.glob(os.path.join(d, ".run", "plan-*.session")):
                with open(marker, encoding="utf-8") as fh:
                    if fh.read().strip().split(":")[0].lower() == me:
                        cmd = f"wait {polled[0]} --timeout 0"
        except OSError:
            pass
    print(json.dumps({"decision": "block", "reason":
        f"Open polled need(s) {', '.join(polled)}, but no waiter runs. Start "
        f"`~/git/flowy/bin/flowy-state {d} {cmd}` as a background Bash command now, "
        "and handle its output before ending the turn. A foreground `wait` that exits 124 is looped, "
        "never the end of the turn."}))
except SystemExit:
    raise
except Exception as e:
    print(f"flowy-stop-guard: {e}".replace("\n", " "), file=sys.stderr)
sys.exit(0)
