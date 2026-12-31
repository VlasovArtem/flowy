#!/usr/bin/env python3
"""UserPromptSubmit hook: blocks `/flowy-feature` in a session that already has conversation
(an assistant message or a compact summary in the transcript). Run /clear and submit again.
On its own errors it prints one line to stderr and still exits 0 with empty stdout."""
import json, os, re, sys

try:
    if os.path.exists(os.path.expanduser("~/.config/flowy/away.json")):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import flowy_away
        flowy_away.sweep()
except Exception as e:
    print(f"flowy-fresh-guard: away sweep failed: {e}", file=sys.stderr)

try:
    h = json.load(sys.stdin)
    if re.match(r"\s*/flowy-feature(\s|$)", h.get("prompt") or ""):
        dirty = False
        with open(h.get("transcript_path") or "", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                if isinstance(e, dict) and (e.get("type") == "assistant" or e.get("isCompactSummary") is True):
                    dirty = True
                    break
        if dirty:
            print(json.dumps({"decision": "block", "reason":
                "flowy-feature must start in a clean session. Run /clear, then submit /flowy-feature again."}))
except Exception as e:
    print(f"flowy-fresh-guard: {e}", file=sys.stderr)
sys.exit(0)
