"""Missing reviewers of a revmux round: read manifest and events, decide the outcome (task 1 of 921)."""
import json
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # python3 -I does not add it
from flowy_launch import script_argv  # noqa: E402

USAGE = re.compile(r"usage limit|rate limit|rate_limit|quota|insufficient credits", re.I)
RESETS = re.compile(r"try again at (\d{1,2}:\d{2}\s*[AaPp][Mm])")


def reason(text):
    """usage-limit | failed | unknown, from the text of a reviewer's last agent_degraded event."""
    if not text or not str(text).strip():
        return "unknown"
    return "usage-limit" if USAGE.search(str(text)) else "failed"


def resets(text):
    m = RESETS.search(text or "")
    return m.group(1) if m else ""


def _snap(path):
    try:
        st = pathlib.Path(path).stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def snapshot_round(round_dir):
    """State of the metadata files before a run, to tell this run's content from an earlier attempt's."""
    d = pathlib.Path(round_dir)
    return {"manifest": _snap(d / "manifest.json"), "events": _snap(d / "events.jsonl")}


def read_round(round_dir, before=None):
    """(manifest dict | None, events list, warnings list) of a round directory.

    With `before` (from snapshot_round) only what this run wrote counts: an untouched manifest is ignored and
    of events.jsonl only the part appended since (the whole file when it was replaced)."""
    d = pathlib.Path(round_dir)
    warnings = []
    manifest = None
    if before is not None and before.get("manifest") is not None and _snap(d / "manifest.json") == before["manifest"]:
        warnings.append("manifest.json was not rewritten by this run")
    else:
        try:
            data = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
            if isinstance(data, dict):
                manifest = data
            else:
                warnings.append("manifest.json is not an object")
        except FileNotFoundError:
            warnings.append("manifest.json not found")
        except (OSError, ValueError) as exc:
            warnings.append(f"manifest.json cannot be read: {exc}")
    events = []
    try:
        raw = (d / "events.jsonl").read_bytes()
        old = (before or {}).get("events")
        if old is not None:
            if len(raw) > old[1]:
                raw = raw[old[1]:]  # appended by this run
            elif _snap(d / "events.jsonl") == old:
                raw = b""
        for line in raw.decode("utf-8", errors="replace").splitlines():
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                events.append(obj)
    except OSError:
        pass
    return manifest, events, warnings


def _is_verify(name):
    return str(name).startswith("verify")


def _agents(manifest):
    """name -> agent dict. revmux writes a list of objects with `name`; a plain mapping is accepted too."""
    agents = manifest.get("agents") if isinstance(manifest, dict) else None
    if isinstance(agents, dict):
        return agents
    if isinstance(agents, list):
        return {a["name"]: a for a in agents if isinstance(a, dict) and a.get("name")}
    return {}


def missing_entries(manifest, events):
    degraded_events = [e for e in events if (e.get("kind") or e.get("type")) == "agent_degraded" and e.get("agent")]
    if isinstance(manifest, dict):
        names = [n for n in (manifest.get("degraded") or []) if not _is_verify(n)]
    else:
        names = []
        for e in degraded_events:
            if e["agent"] not in names and not _is_verify(e["agent"]):
                names.append(e["agent"])
    agents = _agents(manifest)
    out = []
    for name in names:
        info = agents.get(name) if isinstance(agents.get(name), dict) else {}
        text = ""
        for e in degraded_events:
            if e["agent"] == name:
                text = str(e.get("text") or "")
        out.append({
            "name": name,
            "provider": info.get("executor") or "",
            "model": info.get("actual_model") or info.get("requested_model") or "",
            "lenses": list(info.get("lenses") or []),
            "reason": reason(text),
            "detail": text,
            "resets": resets(text),
        })
    return out


def finished(manifest, missing):
    gone = {m["name"] for m in missing}
    out = []
    for name, info in _agents(manifest).items():
        if name in gone or _is_verify(name) or not isinstance(info, dict):
            continue
        out.append({"name": name, **info, "provider": info.get("executor") or ""})
    return out


def decide(missing, finished):
    """(outcome, code): ok | degraded | paused | failed."""
    if not missing:
        return "ok", ""
    if any(m["provider"] == "claude" and m["reason"] == "usage-limit" for m in missing):
        return "paused", "usage_limit"
    fin_claude = any((f.get("provider") or f.get("executor")) == "claude" for f in finished)
    if not fin_claude and all(m["reason"] == "usage-limit" for m in missing):
        return "paused", "usage_limit"
    if fin_claude and all(m["provider"] != "claude" for m in missing):
        return "degraded", ""
    return "failed", "reviewer_missing"


def need_text(task_n, missing):
    parts = []
    for m in missing:
        p = f"{m['name']} ({m['provider']}) {m['reason']}"
        if m.get("resets"):
            p += f", resets {m['resets']}"
        parts.append(p)
    return f"review of task {task_n} paused: " + "; ".join(parts) + "; answer retry after the reset"


def raise_need(feature_dir, task_n, text, run=subprocess.run):
    """Write the board need task-<n> through flowy-state; False when it could not be written. Never raises."""
    fdir = pathlib.Path(feature_dir)
    if not (fdir / "state.json").is_file():
        return False
    cmd = [*script_argv(pathlib.Path(__file__).resolve().parent / "flowy-state"), str(fdir), "need", f"task-{task_n}", text,
           "--task", str(task_n), "--reply", "board", "--poll", "--kind", "question",
           "--option", "retry", "--option", f"close task {task_n}"]
    try:
        r = run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


# --- fallback run (task 3 of 921): stubs, filled in by the implementation ---

def parse_fallback_model(value):
    """auto | none | <executor>/<model>[:<effort>]; ValueError for an invalid value."""
    return ""


def auto_model(finished):
    return ""


def fallback_profile(text, name, missing, model):
    return ""


def merge_findings(first, second):
    return []


def merge_reports(a, b, model):
    return ""


def plan_fallback(rm_cfg, outcome, finished=()):
    """The fallback model when `outcome` is degraded and the key allows a run, else None."""
    return None
