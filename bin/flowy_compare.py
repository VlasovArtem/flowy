"""Model-free compare report of two task sets on the #657 Part 7 metrics (ADR 0006, ADR 0007).

`select` names the tasks of a set, `collect` reads their cost snapshots, events and findings, `compare` puts two
sets side by side (grouped by review level and diff-size band), `render` prints the report. A metric with no source
is None (printed `n/a`); a model without a price is listed in `unpriced` and left out of dollar totals."""
import datetime
import json
import os
import pathlib
import re
import statistics
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import flowy_cost_readers  # noqa: E402
import flowy_events  # noqa: E402
import flowy_statefile  # noqa: E402

TOKEN_FIELDS = ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")
BANDS = ("<100", "100-400", ">400", "unknown")
SMALL = 5
PLANNING_STEPS = ("specs", "plan", "decompose", "planning")
DATE_RANGE = re.compile(r"(\d{4}-\d\d-\d\d)\.\.(\d{4}-\d\d-\d\d)$")
BIN = pathlib.Path(__file__).resolve().parent
ROW_NUMBERS = ("cost_usd", "tokens", "retry_usd", "decider_usd", "red_invalid", "red_runs", "ci_failures",
               "failed_unit_checks", "accepted_critical_major", "questions")


class TaskRef:
    def __init__(self, feature="", task="", key=""):
        self.feature, self.task, self.key = feature, task, key


def _state(ws_dir, feature):
    try:
        state = flowy_statefile.load(pathlib.Path(ws_dir) / "features" / feature)
    except (OSError, ValueError):
        return None
    return state if isinstance(state, dict) else None


def _task_order(n):
    return (0, int(n), "") if str(n).isdigit() else (1, 0, str(n))


def select(ws_dir, spec):
    """The tasks a set spec names: comma-separated feature names, `feature#n` or `YYYY-MM-DD..YYYY-MM-DD`
    (over `tasks.<n>.created`); closed tasks of a feature name or a range are skipped."""
    refs = []
    features = pathlib.Path(ws_dir) / "features"
    for item in (s.strip() for s in spec.split(",")):
        if not item:
            continue
        m = DATE_RANGE.match(item)
        if m:
            names = sorted(d.name for d in features.iterdir() if (d / "state.json").is_file()) \
                if features.is_dir() else []
            for name in names:
                tasks = (_state(ws_dir, name) or {}).get("tasks") or {}
                for n in sorted(tasks, key=_task_order):
                    t = tasks[n] if isinstance(tasks[n], dict) else {}
                    created = str(t.get("created") or "")[:10]
                    if t.get("stage") != "closed" and m.group(1) <= created <= m.group(2):
                        refs.append(TaskRef(name, str(n), f"{name}#{n}"))
        elif "#" in item:
            name, _, n = item.partition("#")
            tasks = (_state(ws_dir, name) or {}).get("tasks")
            if tasks is None:
                raise ValueError(f"unknown feature {name}")
            if n not in tasks:
                raise ValueError(f"unknown task {item}")
            refs.append(TaskRef(name, n, item))
        else:
            state = _state(ws_dir, item)
            if state is None:
                raise ValueError(f"unknown feature {item}")
            tasks = state.get("tasks") or {}
            for n in sorted(tasks, key=_task_order):
                t = tasks[n] if isinstance(tasks[n], dict) else {}
                if t.get("stage") != "closed":
                    refs.append(TaskRef(item, str(n), f"{item}#{n}"))
    seen, out = set(), []
    for r in refs:
        if r.key not in seen:
            seen.add(r.key)
            out.append(r)
    return out


def _stat(values, *names):
    values = [v for v in values if v is not None]
    if not values:
        return dict.fromkeys(names)
    fns = {"median": statistics.median, "mean": statistics.mean, "total": sum}
    return {n: fns[n](values) for n in names}


def _read_snapshots(fdir, tasks=True):
    """Snapshots of a task dir (`tasks=True`) or the feature-level ones of a feature dir."""
    if tasks:
        return flowy_cost_readers.load_snapshots(fdir)
    out = []
    for p in sorted((pathlib.Path(fdir) / "cost").glob("*.json")):
        try:
            s = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(s, dict) and isinstance(s.get("session_id"), str) and isinstance(s.get("models"), dict):
            out.append(s)
    return out


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _usd(snap):
    """(usd of a snapshot, models without a price)."""
    models = snap.get("models") or {}
    unpriced = [m for m, row in models.items() if isinstance(row, dict) and row.get("usd") is None]
    usd = _num(snap.get("usd"))
    if usd is None:
        usd = sum(_num(r.get("usd")) or 0 for r in models.values() if isinstance(r, dict))
    return usd, unpriced


def _tokens(snap):
    return sum(_num(row.get(f)) or 0 for row in (snap.get("models") or {}).values() if isinstance(row, dict)
               for f in TOKEN_FIELDS)


def _front_matter(path, key):
    try:
        lines = pathlib.Path(path).read_text(encoding="utf-8").split("\n")
    except (OSError, UnicodeError):
        return None
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        k, _, v = line.partition(":")
        if k.strip() == key:
            return v.strip().strip("'\"") or None
    return None


def _band(size):
    if size is None:
        return "unknown"
    return "<100" if size < 100 else "100-400" if size <= 400 else ">400"


def _gh(argv, fdir):
    """JSON of `gh` through the shared runner (workspace credential); None on any failure or offline."""
    if os.environ.get("FLOWY_COMPARE_OFFLINE"):
        return None
    try:
        import flowy_github
        r = flowy_github.run_gh(argv, cwd=str(fdir), feature_dir=str(fdir), timeout=120)
        return json.loads(r.stdout) if r.returncode == 0 else None
    except Exception:  # GitHubError, timeout, bad JSON: all mean "no source"
        return None


def _gh_pr_size(repo, pr, fdir):
    data = _gh(["pr", "view", str(pr), "--repo", repo, "--json", "additions,deletions"], fdir) if repo else None
    if not isinstance(data, dict) or _num(data.get("additions")) is None or _num(data.get("deletions")) is None:
        return None
    return data["additions"] + data["deletions"]


def _gh_bug_issues(repo, fdir):
    data = _gh(["issue", "list", "--repo", repo, "--label", "bug", "--state", "all", "--limit", "500",
                "--json", "number,title,body"], fdir) if repo else None
    return data if isinstance(data, list) else None


def _names_pr(issue, pr, repo=""):
    text = f"{issue.get('title') or ''}\n{issue.get('body') or ''}"
    pattern = rf"(?<![\w#])#{pr}(?!\d)"
    if repo:
        pattern += rf"|github\.com/{re.escape(repo)}/pull/{pr}(?!\d)"
    return bool(re.search(pattern, text, re.IGNORECASE))


def _utc(ts):
    """Epoch seconds of an event or transcript stamp; a stamp without an offset is local time (events)."""
    try:
        t = datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.timestamp()


MAPPED_AGENTS = {"implementer", "template-implementer", "fixer", "pr-fixer", "code-reviewer",
                 "security-reviewer", "verifier"}


def _mapped_agent(path):
    try:
        meta = json.loads(path.with_suffix(".meta.json").read_text())
        return isinstance(meta, dict) and meta.get("agentType") in MAPPED_AGENTS
    except (OSError, ValueError):
        return False


def _planning_fraction(home, snap, first_event, split=False):
    """Share of an orchestrator snapshot's cost requested before the first event (epoch seconds), from its
    transcript and subagent transcripts, over the requests the snapshot recorded; None when there is no event,
    no transcript or no priced request."""
    session_id = snap.get("session_id")
    base = pathlib.Path(home) / ".claude" / "projects"
    if first_event is None or not session_id or "/" in session_id or not base.is_dir():
        return None
    skip = (snap.get("before_bind") or {}).get("requests") or 0
    updated = _utc(snap.get("updated")) if snap.get("updated") else None
    for path in sorted(base.glob(f"*/{session_id}.jsonl")):
        paths = [path] + sorted(p for p in path.with_suffix("").glob("subagents/*.jsonl")
                                if not (split and _mapped_agent(p)))  # mapped ones have their own files
        got = flowy_cost_readers.split_cost(paths, first_event, skip=skip if isinstance(skip, int) else 0,
                                            until=None if updated is None else updated + 2)
        if got:
            return got[0] / (got[0] + got[1])
    return None


def _transcript_startup(home, session_id):
    base = pathlib.Path(home) / ".claude" / "projects"
    if not session_id or "/" in session_id or not base.is_dir():
        return None
    for path in sorted(base.glob(f"*/{session_id}.jsonl")):
        got = flowy_cost_readers.startup_tokens(path)
        if got:
            return got["tokens"]
    return None


def collect(ws_dir, tasks, pr_size=None, bug_issues=None, home=None, cached_sizes=None):
    """Per-task rows, aggregate metrics, unpriced models and cached PR sizes of a task set."""
    home = pathlib.Path(home) if home else pathlib.Path.home()
    ws_dir = pathlib.Path(ws_dir)
    sizes = dict(cached_sizes or {})
    unpriced, rows = set(), []
    orch = {"planning": 0.0, "run": 0.0, "total": 0.0}
    any_orch = False
    feature_findings = 0
    any_feature_findings = False
    startups, sessions = [], 0
    bugs_cache = {}
    by_feature = {}
    for t in tasks:
        by_feature.setdefault(t.feature, []).append(t)
    any_bugs = False
    for feature, refs in by_feature.items():
        fdir = ws_dir / "features" / feature
        state = _state(ws_dir, feature) or {}
        repo = state.get("github_repo") or ""
        has_events = (fdir / "events.jsonl").is_file()
        events = flowy_events.read_events(fdir) if has_events else []
        findings, has_findings = [], False
        try:
            lines = (fdir / "findings.jsonl").read_text().splitlines()
            has_findings = True
            for line in lines:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    findings.append(row)
        except OSError:
            pass
        # AC-35 review findings: every stage but the task-scoped analysis; accepted critical and major only
        counted = [f for f in findings if f.get("stage") != "analyze" and f.get("status") == "accepted"
                   and f.get("severity") in ("critical", "major")]
        first_ts = min((t for t in (_utc(e.get("ts")) for e in events if e.get("ts")) if t is not None), default=None)
        # the feature total is the same whichever tasks are selected: feature-level and every task's snapshots
        feature_snaps = _read_snapshots(fdir, tasks=False)
        by_session = {}
        for snap in feature_snaps:
            by_session.setdefault(snap.get("session_id"), []).append(snap)
        phased = {sid for sid, group in by_session.items()
                  if any(s.get("step") in PLANNING_STEPS for s in group)}
        for snap in feature_snaps:
            usd, bad = _usd(snap)
            unpriced.update(bad)
            orch["total"] += usd
            step = snap.get("step")
            if snap.get("session_id") in phased:
                if step in PLANNING_STEPS:
                    orch["planning"] += usd
                    any_orch = True
                elif step == "orchestrator" or snap.get("subagent"):
                    orch["run"] += usd
                    any_orch = True
                continue
            if snap.get("subagent"):
                orch["run"] += usd
                any_orch = True
            elif step == "orchestrator":
                any_orch = True
                frac = _planning_fraction(home, snap, first_ts, any(
                    s.get("subagent") for s in by_session.get(snap.get("session_id"), [])))
                if frac is not None:
                    orch["planning"] += usd * frac
                    orch["run"] += usd * (1 - frac)
                else:
                    upd = _utc(snap.get("updated")) if snap.get("updated") else None
                    kind = "planning" if first_ts is not None and upd is not None and upd < first_ts else "run"
                    orch[kind] += usd
        for other in (state.get("tasks") or {}):
            for snap in _read_snapshots(fdir / "tasks" / str(other)):
                usd, bad = _usd(snap)
                unpriced.update(bad)
                orch["total"] += usd
        whole = {str(n) for n, t in (state.get("tasks") or {}).items()
                 if not (isinstance(t, dict) and t.get("stage") == "closed")} <= {r.task for r in refs}
        if whole and has_findings:
            any_feature_findings = True
            feature_findings += sum(1 for f in counted if f.get("task") in (None, ""))
        for ref in refs:
            n = ref.task
            task = (state.get("tasks") or {}).get(n)
            task = task if isinstance(task, dict) else {}
            snaps = _read_snapshots(fdir / "tasks" / n)
            cost = tokens = 0 if snaps else None
            seen_startup = {}
            for s in snaps:
                usd, bad = _usd(s)
                unpriced.update(bad)
                cost += usd
                tokens += _tokens(s)
                start = (s.get("startup") or {}).get("tokens") if isinstance(s.get("startup"), dict) else None
                sid = s.get("session_id")
                key = sid if sid is not None else ("none", len(seen_startup))
                if key in seen_startup:
                    if _num(seen_startup[key][1]) is None and _num(start) is not None:
                        seen_startup[key] = (sid, start)
                    continue
                seen_startup[key] = (sid, start)
            for sid, start in seen_startup.values():
                if _num(start) is None:
                    start = _transcript_startup(home, sid)
                sessions += 1
                if _num(start) is not None:
                    startups.append(start)
            tests = sorted((s for s in snaps if s.get("step") == "tests"), key=lambda s: str(s.get("updated") or ""))
            mine = [e for e in events if str(e.get("task")) == n]
            count = lambda type_: sum(1 for e in mine if e.get("type") == type_) if has_events else None  # noqa: E731
            pr = task.get("pr")
            key = f"{repo}#{pr}"
            size = None
            if pr is not None:
                if key in sizes:
                    size = sizes[key]
                else:
                    size = pr_size(pr) if pr_size else _gh_pr_size(repo, pr, fdir)
                    if size is not None:
                        sizes[key] = size
            cache_key = "" if bug_issues is not None else repo
            if cache_key not in bugs_cache:
                bugs_cache[cache_key] = bug_issues() if bug_issues is not None else _gh_bug_issues(repo, fdir)
            issues = bugs_cache[cache_key]
            if issues is None:
                bugs = None
            else:
                any_bugs = True
                bugs = sum(1 for i in issues if isinstance(i, dict) and pr is not None and _names_pr(i, pr, repo))
            rows.append({
                "key": ref.key, "feature": feature, "task": n,
                "review": _front_matter(fdir / "tasks" / n / "0_plan.md", "review") or "unknown",
                "band": _band(size), "flowy_version": task.get("flowy_version") or "unknown", "pr_size": size,
                "cost_usd": cost, "tokens": tokens,
                "retry_usd": sum(_usd(s)[0] for s in tests[1:]) if snaps else None,
                "decider_usd": sum(_usd(s)[0] for s in snaps if s.get("step") == "decider") if snaps else None,
                "bugs": bugs,
                "red_invalid": count("red-invalid"),
                "red_runs": sum(count(t) for t in ("red-invalid", "red-ok", "red-unjudged")) if has_events else None,
                "ci_failures": count("ci-failed"),
                "failed_unit_checks": sum(1 for e in mine if e.get("type") == "checks-failed"
                                          and "unit" in ((e.get("data") or {}).get("failed") or []))
                if has_events else None,
                "accepted_critical_major": sum(1 for f in counted if str(f.get("task")) == n)
                if has_findings else None,
                "questions": sum(1 for e in mine if e.get("type") == "question"
                                and (e.get("data") or {}).get("kind") != "visual-ok") if has_events else None,
            })
    metrics = aggregate(rows)
    if any_feature_findings:
        metrics["accepted_critical_major"] = (metrics["accepted_critical_major"] or 0) + feature_findings
    metrics["orchestrator_share"] = {k: (orch[k] / orch["total"] if orch["total"] and any_orch else None)
                                     for k in ("planning", "run")}
    metrics["startup_tokens"] = _stat(startups, "median", "mean") if startups else None
    metrics["startup_sessions"] = f"{len(startups)} of {sessions}"
    if not any_bugs:
        metrics["bugs_after_merge"] = None
    return {"tasks": rows, "metrics": metrics, "unpriced": sorted(unpriced), "pr_sizes": sizes}


def aggregate(rows):
    """The metrics that follow from the per-task rows alone."""
    col = lambda name: [r.get(name) for r in rows]  # noqa: E731
    def total(name):
        vals = [v for v in col(name) if v is not None]
        return sum(vals) if vals else None
    bugs = col("bugs")
    questions = [v for v in col("questions") if v is not None]
    invalid, runs = total("red_invalid"), total("red_runs")
    return {
        "tasks": len(rows),
        "cost_usd": _stat(col("cost_usd"), "median", "mean"),
        "tokens": _stat(col("tokens"), "median", "mean"),
        "red_invalid": None if invalid is None or runs is None else {"invalid": invalid, "runs": runs},
        "retry_usd": {**_stat(col("retry_usd"), "mean"), "total": total("retry_usd")} if total("retry_usd") is not None
        else None,
        "decider_usd": _stat(col("decider_usd"), "median", "mean"),
        "ci_failures": total("ci_failures"),
        "failed_unit_checks": total("failed_unit_checks"),
        "accepted_critical_major": total("accepted_critical_major"),
        "bugs_after_merge": None if not rows or any(b is None for b in bugs) else sum(bugs),
        "overruled_answers": None,
        "questions_per_task": sum(questions) / len(questions) if questions else None,
    }


def from_rows(saved):
    """A report rebuilt from a saved file: its rows are regrouped, its metrics kept."""
    return {"tasks": saved.get("tasks") or [], "unpriced": saved.get("unpriced") or [],
            "pr_sizes": saved.get("pr_sizes") or {},
            "metrics": {k: v["a"] for k, v in (saved.get("metrics") or {}).items()}}


def _side(rows):
    costs = [r.get("cost_usd") for r in rows]
    return {"count": len(rows), **_stat(costs, "median", "mean")}


def compare(a, b, group_by=("review", "band")):
    """Both sides' metrics and the groups (default: review level and diff-size band)."""
    names = list(dict.fromkeys([*a["metrics"], *b["metrics"]]))
    metrics = {k: {"a": a["metrics"].get(k), "b": b["metrics"].get(k)} for k in names}
    keys = {tuple(r.get(g) or "unknown" for g in group_by) for rows in (a["tasks"], b["tasks"]) for r in rows}
    present = [not a.get("omitted"), not b.get("omitted")]
    groups = []
    for key in sorted(keys):
        def pick(rows):
            return [r for r in rows if tuple(r.get(g) or "unknown" for g in group_by) == key]
        sa, sb = _side(pick(a["tasks"])), _side(pick(b["tasks"]))
        small = any(p and s["count"] < SMALL for p, s in zip(present, (sa, sb)))
        groups.append({**dict(zip(group_by, key)), "a": sa, "b": sb, "small": small})
    return {"metrics": metrics, "groups": groups, "group_by": list(group_by),
            "unpriced": sorted(set(a.get("unpriced") or []) | set(b.get("unpriced") or []))}


def _fmt(v, kind="num"):
    if v is None:
        return "n/a"
    if kind == "usd":
        return f"${v:,.2f}"
    if kind == "pct":
        return f"{v * 100:.1f}%"
    if isinstance(v, float):
        return f"{v:,.2f}"
    return f"{v:,}" if isinstance(v, int) else str(v)


def _cell(v, kind):
    """One side of a metric: a dict of figures or a plain value."""
    if isinstance(v, dict):
        if "invalid" in v:
            return f"{v['invalid']} of {v['runs']}"
        kinds = {"median": kind, "mean": kind, "total": kind, "planning": "pct", "run": "pct"}
        return " ".join(f"{k} {_fmt(x, kinds.get(k, kind))}" for k, x in v.items())
    return _fmt(v, kind)


USD_METRICS = ("cost_usd", "retry_usd", "decider_usd")


def render(report):
    """The text of a compare report."""
    lines = ["metric".ljust(26) + "set A".ljust(44) + "set B"]
    for name, sides in report["metrics"].items():
        kind = "usd" if name in USD_METRICS else "pct" if name == "orchestrator_share" else "num"
        lines.append(name.ljust(26) + _cell(sides["a"], kind).ljust(44) + _cell(sides["b"], kind))
    if report.get("unpriced"):
        lines.append(f"unpriced: {', '.join(report['unpriced'])} (left out of dollar totals)")
    by = report.get("group_by") or ["review", "band"]
    lines += ["", f"groups by {'/'.join(by)}: cost per task (count, median, mean)"]
    for g in report["groups"]:
        label = "/".join(str(g.get(k)) for k in by)

        def side(s):
            return f"n={s['count']} median {_fmt(s['median'], 'usd')} mean {_fmt(s['mean'], 'usd')}"
        lines.append(f"{label.ljust(26)}{side(g['a']).ljust(44)}{side(g['b'])}" + ("  (too small)" if g["small"] else ""))
    return "\n".join(lines)


def save_file(report, a, specs, version, b=None):
    """The JSON of a saved report: set A's rows and the compare result."""
    return {"version": version, "created": datetime.datetime.now().replace(microsecond=0).isoformat(),
            "sets": specs, "tasks": a["tasks"], "unpriced": a.get("unpriced") or [],
            "report_unpriced": report.get("unpriced") or [],
            "metrics": report["metrics"], "groups": report["groups"],
            "pr_sizes": {**((b or {}).get("pr_sizes") or {}), **a.get("pr_sizes", {})}}
