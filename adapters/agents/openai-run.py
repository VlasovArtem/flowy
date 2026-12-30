#!/usr/bin/env python3
"""One-shot OpenAI Responses API call for a flowy reviewer role (see ./openai)."""
import argparse, json, os, pathlib, re, subprocess, sys, urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "bin"))
from flowy_launch import script_argv  # noqa: E402

LIMIT = 400_000  # characters of context

def read(p):
    try:
        return pathlib.Path(p).read_text(errors="replace")
    except OSError:
        return ""

def snapshot(task, model, u):
    """Cost snapshot in the format flowy-cost.py renders (ADR 0007). A model without a price in
    pricing.json stays unpriced: its tokens are shown, never $0."""
    spawn = os.environ.get("FLOWY_SPAWN") or f"openai-{os.getpid()}"
    cached = (u.get("input_tokens_details") or {}).get("cached_tokens", 0) or 0
    fields = {"input": max((u.get("input_tokens", 0) or 0) - cached, 0), "output": u.get("output_tokens", 0) or 0,
              "cache_read": cached, "cache_write_5m": 0, "cache_write_1h": 0, "messages": 1}
    price = json.loads((pathlib.Path(__file__).resolve().parents[2] / "pricing.json").read_text())["models"].get(model)
    usd = round(sum(fields[k] * price[k] for k in ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")) / 1e6, 4) if price else None
    snap = {"session_id": spawn, "spawn": os.environ.get("FLOWY_SPAWN"), "step": os.environ.get("FLOWY_STEP", "unknown"),
            "event": "openai-run", "models": {model: fields | {"usd": usd}}, "usd": usd or 0.0}
    (task / "cost").mkdir(parents=True, exist_ok=True)
    (task / "cost" / f"{spawn}.json").write_text(json.dumps(snap, indent=1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--brief", required=True); ap.add_argument("--model", required=True); ap.add_argument("--effort")
    a = ap.parse_args()
    brief = read(a.brief)
    m = re.search(r"^OUTPUT:[ \t]*(\S.*?)[ \t\r]*$", brief, re.M)
    if not m:
        sys.exit("openai-run: the brief needs an 'OUTPUT: <path>' line")
    out = pathlib.Path(m.group(1))
    task = pathlib.Path(os.environ.get("FLOWY_TASK_DIR", "."))
    base = os.environ.get("FLOWY_BASE") or subprocess.run(
        [*script_argv(pathlib.Path(__file__).resolve().parents[2] / "bin/flowy"), "ws", "git.base"],
        capture_output=True, text=True).stdout.strip() or "main"
    given = re.search(r"^RANGE:[ \t]*(\S+)[ \t]*$", brief, re.M)
    if given:
        rng = given.group(1)
        if rng.startswith("-"):
            sys.exit(f"openai-run: RANGE must be a revision range, not an option: {rng}")
        r = subprocess.run(["git", "diff", rng, "--"], capture_output=True, text=True)
        if r.returncode or not r.stdout.strip():
            sys.exit(f"openai-run: no diff for RANGE {rng}: {r.stderr.strip() or 'empty diff'}")
        diff = r.stdout
    else:
        rng = f"origin/{base}...HEAD"
        diff = subprocess.run(["git", "diff", rng], capture_output=True, text=True).stdout
    accepted = ""
    m = re.search(r"^ACCEPTED:[ \t]*(\S+)[ \t]*$", brief, re.M)
    if m and m.group(1) != "none":
        accepted = read(m.group(1))
        if not accepted.strip():
            sys.exit(f"openai-run: ACCEPTED file is missing or empty: {m.group(1)}")
    parts = [("BRIEF", brief)]
    for name in ("AGENTS.md", "CLAUDE.md"):
        if os.path.exists(name):
            parts.append((name, read(name)))
    parts += [("TASK PLAN", read(task / "0_plan.md")), ("FEATURE SPECS", read(task.parent.parent / "0_specs.md")),
              ("ACCEPTED FINDINGS", accepted), (f"DIFF {rng}", diff)]
    text = "\n\n".join(f"===== {k} =====\n{v}" for k, v in parts if v)[:LIMIT]
    body = {"model": a.model, "input": text + "\n\nYou cannot run tools or open files: answer from the material above. "
            "Return only the content of the output file."}
    if a.effort:
        body["reasoning"] = {"effort": a.effort}
    key = os.environ.get(os.environ.get("FLOWY_OPENAI_KEY_ENV", "OPENAI_API_KEY"))
    if not key:
        sys.exit("openai-run: OPENAI_API_KEY is not set")
    req = urllib.request.Request(os.environ.get("FLOWY_OPENAI_URL", "https://api.openai.com/v1/responses"),
                                 data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=900) as r:
        resp = json.load(r)
    answer = resp.get("output_text") or "".join(
        c.get("text", "") for item in resp.get("output", []) for c in item.get("content") or [] if c.get("type") == "output_text")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(answer.rstrip() + "\n")
    snapshot(task, a.model, resp.get("usage") or {})
    print(f"openai-run: wrote {out} ({len(answer)} chars)")

if __name__ == "__main__":
    main()
