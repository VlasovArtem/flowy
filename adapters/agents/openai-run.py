#!/usr/bin/env python3
"""One-shot OpenAI Responses API call for a flowy reviewer role (see ./openai)."""
import argparse, json, os, pathlib, re, subprocess, sys, urllib.request

LIMIT = 400_000  # characters of context

def read(p):
    try:
        return pathlib.Path(p).read_text(errors="replace")
    except OSError:
        return ""

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--brief", required=True); ap.add_argument("--model", required=True); ap.add_argument("--effort")
    a = ap.parse_args()
    brief = read(a.brief)
    m = re.search(r"^OUTPUT:\s*(\S+)", brief, re.M)
    if not m:
        sys.exit("openai-run: the brief needs an 'OUTPUT: <path>' line")
    out = pathlib.Path(m.group(1))
    task = pathlib.Path(os.environ.get("FLOWY_TASK_DIR", "."))
    base = os.environ.get("FLOWY_BASE") or subprocess.run(
        [str(pathlib.Path(__file__).resolve().parents[2] / "bin/flowy"), "ws", "git.base"],
        capture_output=True, text=True).stdout.strip() or "main"
    diff = subprocess.run(["git", "diff", f"origin/{base}...HEAD"], capture_output=True, text=True).stdout
    parts = [("BRIEF", brief)]
    for name in ("AGENTS.md", "CLAUDE.md"):
        if os.path.exists(name):
            parts.append((name, read(name)))
    parts += [("TASK PLAN", read(task / "0_plan.md")), ("FEATURE SPECS", read(task.parent.parent / "0_specs.md")),
              (f"DIFF origin/{base}...HEAD", diff)]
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
    print(f"openai-run: wrote {out} ({len(answer)} chars)")

if __name__ == "__main__":
    main()
