"""The reports of a shipped task: result.md, review.md, the PR title and body; the findings go to the ledger.

Findings, verdicts and resolutions come from events.jsonl, because the flow drops them. All text written by an
agent is data: it is made inert (no mention, issue reference or closing keyword) and fenced; the cells of the
review.md table are inert but not fenced.
"""
import json
import os
import pathlib
import re
import subprocess
import sys

import flowy_events
import flowy_scope
import flowy_statefile  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
RANK = {"minor": 0, "major": 1, "critical": 2}
FOLLOW_UP = "follow-up"  # an unfixed minor finding; the ledger has no such status and keeps "dropped"
TEXT_LIMIT = 1000
_KEYWORDS = r"\b(c)(lose[sd]?)\b|\b(f)(ix(?:es|ed)?)\b|\b(r)(esolve[sd]?)\b"
_KEYWORD = re.compile(f"(?i){_KEYWORDS}")
# a keyword that an issue reference follows: the only one split in a title
_CLOSING = re.compile(rf"(?i)(?:{_KEYWORDS})(?=\s*:?\s*(?:#\d|gh-\d|[\w.-]+/[\w.-]+#\d|https?://))")
TYPES = {"feature": "feat", "bug": "fix", "bugfix": "fix"}


def frontmatter(plan):
    lines = plan.splitlines()
    fields = {}
    if lines and lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                break
            key, sep, value = line.partition(":")
            if sep and key.strip():
                fields[key.strip()] = value.strip().strip("\"'")
    return fields


def commit_type(front, feature_dir):
    """The task plan's type, else the feature's (front matter of 1_plan.md), else feat."""
    try:
        feature = frontmatter((feature_dir / "1_plan.md").read_text(encoding="utf-8", errors="replace"))
    except FileNotFoundError:
        feature = {}
    kind = front.get("type") or feature.get("type") or "feat"
    return TYPES.get(kind, kind)


def ticket(state, task, feature_dir):
    """The feature ticket, else the task issue, else the feature name."""
    issue = f"#{str(task['issue']).lstrip('#')}" if task.get("issue") else ""
    return state.get("ticket") or issue or state.get("feature") or feature_dir.name


def goal_acs(plan):
    return list(dict.fromkeys(re.findall(r"\bAC-\d+\b", flowy_scope.section(plan, "Goal"))))


def test_rows(plan):
    """[(AC ids, test name, kind)] of the "Tests first" table."""
    rows = []
    for cells in flowy_scope.table(flowy_scope.section(plan, "Tests first")):
        name = cells[2].replace("`", "").strip().replace(" ", "_") if len(cells) > 2 else ""
        if name:
            rows.append((re.findall(r"\bAC-\d+\b", cells[1]), name, cells[3] if len(cells) > 3 else "unit"))
    return rows


def inert(value, title=False):
    """No mention, issue reference or closing keyword survives; a title keeps a keyword with no reference."""
    text = str(value).replace("\0", "")
    text = (_CLOSING if title else _KEYWORD).sub(lambda m: "\u200b".join(g for g in m.groups() if g), text)
    text = re.sub(r"(?i)\b(gh)-(?=\d)", "\\1\u200b-", text)
    return text.replace("@", "@\u200b").replace("#", "#\u200b").replace("://", ":\u200b//")


_CAPTURE_PATH = re.compile(r"(?:/[^\s`'\"|()<>]+)*/(?=[^/\s]+/tasks/[^/\s]+/visual/)")


def scrub_paths(text, features=None):
    """Text for the PR: a local path to a capture is shown relative to the features folder."""
    text = str(text)
    if features is not None:
        for root in {str(features), os.path.realpath(features)}:
            text = text.replace(root.rstrip("/") + "/", "")
    return _CAPTURE_PATH.sub("", text)


def cell(value):
    return " ".join(inert(value).split()).replace("|", "\\|")[:TEXT_LIMIT]


def fenced(text):
    text = inert(text)
    fence = "`" * max([3] + [len(run) + 1 for run in re.findall(r"`+", text)])
    return f"{fence}text\n{text}\n{fence}"


def _items(data, key):
    return [i for i in data.get(key) or [] if isinstance(i, dict) and i.get("id")]


def spawn_names(task_dir):
    """{spawn: name} of the task's sessions.jsonl; unreadable lines are skipped."""
    names = {}
    for row in _rows(task_dir / ".run" / "sessions.jsonl"):
        if row.get("spawn") and row.get("name"):
            names[str(row["spawn"])] = str(row["name"])
    return names


def _rows(path):
    """The JSON objects of a .jsonl file; [] when it is missing, other lines are skipped."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
    except FileNotFoundError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def history(events, flow, names):
    """(findings by id, verdicts by id, resolutions by id, fixed minor ids, validation lines) of a task's events.

    `names` maps a spawn to its name: the producer of a logged result is the launcher, not the reviewer.
    """
    findings, verdicts, resolutions, fixed, validation = {}, {}, {}, set(), []
    for e in events:
        kind, data = e.get("type"), e.get("data") or {}
        producer = e.get("producer") or {}
        if kind == "review-done":
            for f in _items(data, "findings"):
                old = findings.get(f["id"])
                if not old or RANK.get(f.get("severity"), 0) > RANK.get(old.get("severity"), 0):
                    reviewer = names.get(str(producer.get("session"))) or producer.get("name") or "reviewer"
                    findings[f["id"]] = dict(f, reviewer=reviewer)
        elif kind == "verified":
            verdicts.update({v["id"]: v for v in _items(data, "verdicts")})
        elif kind == "fixed":
            resolutions.update({r["id"]: r for r in _items(data, "resolutions")})
            claimed = data.get("minors_fixed")
            fixed.update(i for i in (claimed if isinstance(claimed, list) else []) if isinstance(i, str))
        elif kind == "checks-passed":
            validation.append(f"passed: {data.get('result')}")
        elif kind == "checks-failed":
            validation.append("failed: " + ", ".join(map(str, data.get("failed") or [])))
    resolutions.update({r["id"]: r for r in _items(flow, "resolutions")})
    return findings, verdicts, resolutions, fixed, validation


def status(verdict, resolution):
    """accepted = fixed or confirmed, rejected = refuted, dropped = not acted on."""
    if confirmed(verdict):
        return "accepted"
    if resolution.get("test") and resolution.get("passed") is True:
        return "accepted"
    if resolution.get("proof"):
        return "rejected"
    result = verdict.get("verdict")
    if result == "CONFIRMED":
        return "accepted"
    return "rejected" if result == "REFUTED" and verdict.get("path") else "dropped"


def confirmed(verdict):
    """As the flow: a finding is accepted by a CONFIRMED verdict with a path, else it is disputed."""
    return verdict.get("verdict") == "CONFIRMED" and bool(verdict.get("path"))


def add_to_ledger(feature_dir, n, findings):
    """One ledger row per finding, once."""
    seen = [str(row.get("note", "")) + " " for row in _rows(feature_dir / "findings.jsonl")
            if str(row.get("task")) == n and row.get("stage") == "review"]
    for f in findings:
        fid = str(f["id"])
        if any(note.startswith(fid + " ") for note in seen):
            continue
        note = f"{fid} {' '.join(str(f.get('text') or f.get('title') or '').split())}"[:TEXT_LIMIT].replace("\0", "")
        severity = f.get("severity") if f.get("severity") in RANK else "minor"
        ledger_status = "dropped" if f["status"] == FOLLOW_UP else f["status"]
        cmd = [sys.executable, "-I", str(HERE / "flowy-findings"), "add", str(feature_dir), "--stage=review",
               f"--task={n}", f"--reviewer={f['reviewer']}", f"--severity={severity}", f"--status={ledger_status}",
               f"--note={note}"]
        verdict = str(f["verdict"].get("verdict", "")).lower()
        if verdict in ("confirmed", "refuted", "unsettled"):
            cmd.append(f"--verdict={verdict}")
        subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL)


def _recorded_pr(path):
    """The PR reference an earlier result.md names."""
    try:
        m = re.search(r"^PR: (\S+) \(draft\)", path.read_text(encoding="utf-8", errors="replace"), re.M)
    except FileNotFoundError:
        return None
    return m and m[1]


VISUAL_START = "<!-- flowy-visual:start -->"
VISUAL_END = "<!-- flowy-visual:end -->"


def visual_rows(visual, features):
    """The screens of a visual result; a compact result's rows are completed from the report of the same round."""
    visual = visual if isinstance(visual, dict) else {}
    rows = [dict(r) for r in visual.get("screens") or [] if isinstance(r, dict)]
    report = visual.get("report")
    if not rows or not isinstance(report, str) or not report or features is None:
        return rows
    try:
        root = pathlib.Path(features).resolve()
        path = (root / report).resolve()
        path.relative_to(root)
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("round") != visual.get("round"):
            return rows
        full = {str(r.get("name")): r for r in data.get("screens") or [] if isinstance(r, dict)}
    except (OSError, ValueError, AttributeError, TypeError):
        return rows
    for row in rows:
        for key, value in (full.get(str(row.get("name"))) or {}).items():
            if row.get(key) is None:
                row[key] = value
    return rows


def visual_section(flow, features=None):
    """The `## Visual check` section of the PR body; empty without screens. No image link, no absolute path."""
    rows = visual_rows((flow or {}).get("visual"), features)
    if not rows:
        return ""
    lines = [VISUAL_START, "## Visual check", "| Screen | Score | max_score | Side by side |", "|---|---|---|---|"]
    for row in rows:
        limit = row.get("max_score")
        path = str(row.get("side_by_side") or "")
        shown = "(local path not shown)" if os.path.isabs(path) else path
        lines.append(f"| {cell(row.get('name'))} | {row.get('score', 0):.3f} | "
                     f"{'none' if limit is None else format(limit, '.3f')} | {cell(shown)} |")
    return "\n".join(lines + [VISUAL_END])


def _visual_span(text):
    """(start, end) of the first complete pair: a start marker, then an end marker, with no other marker between."""
    pos = text.find(VISUAL_END)
    while pos >= 0:
        start = text.rfind(VISUAL_START, 0, pos)
        if start >= 0 and VISUAL_END not in text[start:pos]:
            return start, pos + len(VISUAL_END)
        pos = text.find(VISUAL_END, pos + len(VISUAL_END))
    return None


def visual_block(text):
    """The section from its start marker to the end of its end marker, else None."""
    span = _visual_span(text)
    return None if span is None else text[span[0]:span[1]]


def replace_visual(body, block):
    """`body` with its section replaced by `block`; without both markers the block is appended (nothing is removed)."""
    span = _visual_span(body)
    if span is None:
        return body.rstrip("\n") + "\n\n" + block + "\n"
    return body[:span[0]] + block + body[span[1]:]


def write_reports(task_dir, flow, pr=None, done=False):
    """(title, body_path): writes result.md, review.md and pr-body.md in the task folder.

    `pr` is the URL ship printed; `done` marks the task finished (only `final` does).
    """
    task_dir = pathlib.Path(task_dir)
    feature_dir = task_dir.parent.parent
    plan = (task_dir / "0_plan.md").read_text(encoding="utf-8")
    front = frontmatter(plan)
    n = front.get("task") or task_dir.name
    state = flowy_statefile.load(feature_dir)
    task = (state.get("tasks") or {}).get(n) or {}
    events = [e for e in flowy_events.read_events(feature_dir) if str(e.get("task")) == n]
    by_id, verdicts, resolutions, fixed, validation = history(events, flow or {}, spawn_names(task_dir))

    findings = []
    for fid, f in by_id.items():
        verdict, resolution = verdicts.get(fid, {}), resolutions.get(fid, {})
        state_of = status(verdict, resolution)
        if f.get("severity") == "minor" and not verdict:  # the verifier sees critical and major findings only
            state_of = "accepted" if fid in fixed else FOLLOW_UP
        findings.append(dict(f, verdict=verdict, resolution=resolution, status=state_of))
    add_to_ledger(feature_dir, n, findings)

    name = " ".join(inert(front.get("title") or task.get("title") or f"task {n}", title=True).split())
    scope = f"({front['scope']})" if front.get("scope") else ""
    title = f"{commit_type(front, feature_dir)}{scope}: {ticket(state, task, feature_dir)} | {name}"[:200]
    if not pr:
        pr = _recorded_pr(task_dir / "result.md") or (f"#{task['pr']}" if task.get("pr") else "not opened yet")
    level = cell(front.get("review") or "standard")
    rows = test_rows(plan)
    acs = list(dict.fromkeys(goal_acs(plan) + [ac for ids, _, _ in rows for ac in ids]))
    covered = {ac: [name for ids, name, _ in rows if ac in ids] for ac in acs}
    checks = fenced("\n".join(validation[-20:]) or "no check results recorded")
    counts = {s: sum(f["status"] == s for f in findings) for s in ("accepted", "rejected", "dropped")}
    minors = [f for f in findings if f["status"] == FOLLOW_UP]
    summary = (f"Accepted: {counts['accepted']}. Rejected: {counts['rejected']}. Dropped: {counts['dropped']}. "
               f"Minor follow-ups: {len(minors)}.")
    follow_ups = []
    if minors:
        lines = []
        for f in minors:
            place = f" {f['file']}:{f.get('line', '')}" if f.get("file") else ""
            text = " ".join(str(f.get("text") or f.get("title") or "").split())
            lines.append(f"{f['id']}{place}: {text}"[:TEXT_LIMIT])
        follow_ups = ["", "Minor follow-ups (not verified, not fixed):", fenced("\n".join(lines))]

    result = [f"# Result: task {cell(n)} - {name}", "",
              f"PR: {pr} (draft) · branch {front.get('branch', '')} · "
              f"base {cell(task.get('base') or front.get('base') or 'main')}",
              f"Status: {'DONE' if done else 'IN PROGRESS'}", "", "## ACs", "| AC | Tests |", "|---|---|"]
    result += [f"| {ac} | {', '.join(map(cell, covered[ac])) or 'none'} |" for ac in acs]
    result += ["", "## Validation", checks, "", f"## Review ({level})", summary, *follow_ups, ""]
    signoff = (flow or {}).get("signoff")
    if isinstance(signoff, dict):
        accepted = signoff.get("answer") == "accept"
        note = str(signoff.get("note") or "")
        result += ["## Visual sign-off",
                   "Accepted as is by the developer. Reason:" if accepted else "Approved by the developer."]
        if note:
            result.append(fenced(note))
        result.append("")
    result += ["## Deviations from the plan", "- none recorded", "", "## Cost", "See cost.md.", ""]
    (task_dir / "result.md").write_text("\n".join(result), encoding="utf-8")

    review = [f"# Review ({level})", "",
              "| id | severity | file:line | reviewer | status | verdict | proof | resolution |",
              "|---|---|---|---|---|---|---|---|"]
    texts = []
    for f in findings:
        place = f"{f['file']}:{f.get('line', '')}" if f.get("file") else f["verdict"].get("path", "")
        r = f["resolution"]
        values = (f["id"], f.get("severity", ""), place, f["reviewer"], f["status"], f["verdict"].get("verdict", ""),
                  f["verdict"].get("path", ""), r.get("test") or r.get("proof") or "")
        review.append("| " + " | ".join(map(cell, values)) + " |")
        text = str(f.get("text") or f.get("title") or "")
        if text:
            texts += ["", f"### {cell(f['id'])}", fenced(text[:TEXT_LIMIT])]
    (task_dir / "review.md").write_text("\n".join(review + texts) + "\n", encoding="utf-8")

    section = visual_section(flow or {}, feature_dir.parent)
    body = ([section, ""] if section else []) + ["## ACs", fenced("\n".join(f"{ac}: {', '.join(covered[ac]) or 'none'}" for ac in acs)), "",
            "## Validation", checks, "", f"## Review ({level})", summary, *follow_ups]
    disputed = [f for f in findings if f["resolution"] and not confirmed(f["verdict"])]
    if disputed:
        lines = []
        for f in disputed:
            r = f["resolution"]
            lines.append(f"{f['id']} ({f.get('severity')}, {f['status']}): {r.get('test') or r.get('proof') or ''}")
            lines.append(scrub_paths(f.get("text") or f.get("title") or "", feature_dir.parent)[:TEXT_LIMIT])
        body += ["", "Disputed findings settled by the fixer:", fenced("\n".join(lines))]
    path = task_dir / "pr-body.md"
    path.write_text("\n".join(body)[:60000] + "\n", encoding="utf-8")
    return title, str(path)
