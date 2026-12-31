"""Single-provider review in ship: newest attempts of the revmux rounds, PR section, gate, acceptance digest.

Pure module: reads `<task>/.run/revmux-<round>*.json` and never writes."""
import hashlib
import json
import os
import pathlib
import re

import flowy_away

ROUND = re.compile(r"^revmux-(r\d+)(-.*)?\.json$")
OPEN = "<!-- flowy:review-gap -->"
CLOSE = "<!-- /flowy:review-gap -->"
DRAFT_NOTE = "This PR must stay a draft until the developer accepts the single-provider review."


def newest_attempts(run_dir):
    """{round: (path, summary)}: the newest readable summary of each round (ties: the longer name)."""
    best = {}
    try:
        names = sorted(os.listdir(run_dir))
    except OSError:
        return {}
    for name in names:
        m = ROUND.match(name)
        if not m:
            continue
        path = pathlib.Path(run_dir) / name
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            mtime = path.stat().st_mtime
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        key = (mtime, len(name))
        rnd = m.group(1)
        if rnd not in best or key > best[rnd][0]:
            best[rnd] = (key, path, data)
    return {r: (p, s) for r, (_, p, s) in best.items()}


def _rounds(attempts, outcome):
    return sorted((r, v) for r, v in attempts.items() if v[1].get("outcome") == outcome)


def _natural(item):
    return int(item[0][1:])


def section(attempts, note=False):
    lines = []
    for rnd, (_, s) in sorted(_rounds(attempts, "degraded"), key=_natural):
        names = ", ".join(f"{m.get('name')} ({m.get('provider')}, {m.get('model')})"
                          for m in s.get("missing") or [] if isinstance(m, dict)) or "a reviewer"
        fb = s.get("fallback")
        filled = (f"filled by {fb.get('model')}." if isinstance(fb, dict) and fb.get("outcome") == "ok"
                  else "no fallback ran.")
        lines.append(f"Single-provider review in {rnd}: {names} missing; {filled} The review was single-provider.")
    if not lines:
        return ""
    if note:
        lines.append(DRAFT_NOTE)
    return "\n".join([OPEN, *lines, CLOSE])


def _marker_lines(body, marker):
    """(start, end) offsets of the lines that consist of the marker alone (outside code fences)."""
    out, pos, fenced = [], 0, False
    for line in body.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced and stripped == marker:
            out.append((pos, pos + len(line)))
        pos += len(line)
    return out


def with_section(body, text):
    """Replace the marked section, else append it. An ambiguous or nested pair is never edited: it is left alone
    and the new section is appended (nothing is removed)."""
    body = body or ""
    opens, closes = _marker_lines(body, OPEN), _marker_lines(body, CLOSE)
    if len(opens) == 1 and len(closes) == 1 and opens[0][0] < closes[0][0]:
        a, end = opens[0][0], closes[0][1]
        if text:
            tail = body[end:]
            return body[:a] + text + ("\n" if body[end - 1:end] == "\n" else "") + tail
        head, tail = body[:a].rstrip("\n"), body[end:].lstrip("\n")
        return head + ("\n\n" + tail if head and tail else tail) if (head or tail) else ""
    if opens or closes:
        return body  # ambiguous markers: do not guess
    if not text:
        return body
    return body.rstrip("\n") + "\n\n" + text + "\n" if body.strip() else text + "\n"


def degraded_paths(attempts):
    return [v[0] for _, v in sorted(_rounds(attempts, "degraded"), key=_natural)]


def digest(paths):
    h = hashlib.sha256()
    items = sorted((pathlib.Path(p).name, pathlib.Path(p).read_bytes()) for p in paths)
    for name, data in items:
        h.update(name.encode() + b"\0" + data)
    return h.hexdigest()


def gate(task_level, attempts, accepted_digest, away):
    """(decision, message): `ship`, `blocked` or `draft-note`."""
    for rnd, (_, s) in sorted(attempts.items(), key=_natural):
        out = s.get("outcome")
        if out == "paused" or (out == "failed" and str(s.get("reason") or "").startswith("fallback_failed")):
            return "blocked", (f"round {rnd} {out}: answer the need, then run the round again as "
                               f"{rnd}-retry<m>")
    deg = _rounds(attempts, "degraded")
    if deg and (task_level == "heavy" or any(v[1].get("level") == "heavy" for _, v in deg)):
        if accepted_digest and accepted_digest == digest(degraded_paths(attempts)):
            return "ship", ""
        if away:
            return "draft-note", ""
        rounds = ", ".join(r for r, _ in sorted(deg, key=_natural))
        return "blocked", (f"heavy review was single-provider in {rounds}: run "
                           f'flowy-task-step accept-review --text "<answer>"')
    return "ship", ""


def away_ok(ws_dir):
    g = flowy_away.active_grant()
    return g is not None and g.get("workspace") == os.path.realpath(ws_dir)
