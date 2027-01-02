"""The launch spec and brief of one action of a scripted task (ADR 0032, 0033).

build_spec writes <task>/.run/specs/<action id>.md (agent kinds) and .json, once per action id. All event,
answer, finding and log text goes into a fence: it is data."""
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile

import flowy_agents
from flowy_config import feature_workspace
import flowy_design
import flowy_events
import flowy_evidence
import flowy_schedule_inputs
import flowy_scope
import flowy_tick_report
import flowy_wscmds
from flowy_launch import script_argv
import flowy_statefile  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
BRIEFS = HERE.parent / "skills" / "flowy-task" / "tick"
SCRIPT_KINDS = ("branch", "red", "commit-tests", "commit", "visual", "generate", "check", "gate", "ship", "merge-base", "ci", "signoff", "final")
AGENT_KINDS = ("tests", "implement", "fix", "review", "verify", "decider", "pr-fix")
LOG_LINES = 60
LOG_CHARS = 8000

_READ = ["Read", "Grep", "Glob"]
_GIT = ["Bash(git status*)", "Bash(git diff*)"]
_HISTORY = ["Bash(git log*)", "Bash(git show*)"]
_SHELL = ["Bash(ls *)", "Bash(wc *)"]
# the file and read-only git entries of the flowy-spawn profiles, without its base, gh and flowy grants
PROFILES = {
    "implementer": _READ + ["Edit", "Write"] + _GIT + _HISTORY + _SHELL,
    "fixer": _READ + ["Edit", "Write"] + _GIT + _SHELL,
    "reviewer": _READ + ["Bash(git diff*)"] + _HISTORY + _SHELL,
}
DECISIONS = {
    "question": ("ask", "fail", "plan"),
    "blocked": ("ask", "fail", "plan"),
    "step-failed": ("ask", "fail", "plan"),
    "red-unjudged": ("ask", "fail", "valid", "invalid"),
    "test-change": ("ask", "fail", "allow", "refuse"),
}
FIX_ISSUES = """Report `unresolved`: the ids of the findings you did not close.
For each finding with status `disputed`, add an entry to `resolutions` with its `id` and either:
- `test` and `passed`: a test that reproduces the finding's scenario. `passed: true` means that this test passes
  on your final code, so the finding is closed; the review report lists it as accepted. Write the test first: if
  it fails, fix the code.
- `proof`: the `file:line` that makes the scenario impossible. It closes a protected finding only; the review
  report lists it as rejected.
A disputed finding without such evidence stays open."""
FIX_MINORS = """The minor findings are optional and nobody verified them. After the findings above, fix a minor one only when
it is real and the fix is small, inside the Files table and without a design change. Never report `question` or
`blocked` because of one. List the ids you fixed in `minors_fixed`; the others become follow-ups in the PR."""


def _workspace_env(fdir):
    env = dict(os.environ)
    if fdir is not None and fdir.parent.name == "features":
        name = feature_workspace(fdir)[0]  # ConfigError: an invalid or duplicated name stops the step with its message
        if name:
            env["FLOWY_WS"] = name
    return env


def _flowy(env, *args):
    return subprocess.run([*script_argv(HERE / "flowy"), "ws", *args], env=env, capture_output=True, text=True)


def _default(role, env):
    """The settings of an unset role, as setup writes them: from the enabled accounts, then FLOWY_AGENT."""
    r = _flowy(env, "effective_agent_accounts")
    if r.returncode:
        raise ValueError(f"agents.{role}: {r.stderr.strip()}")
    accounts = json.loads(r.stdout)
    enabled = [provider for provider, profiles in accounts.items() if profiles]
    roles = {role: flowy_agents.default_roles(enabled_providers=enabled)[role]}
    roles, _ = flowy_agents.override_roles(
        roles, env.get("FLOWY_AGENT"), flowy_agents.planner_selector(env), accounts)
    return roles[role]


def _settings(role, env):
    """(provider, model, effort) of `flowy ws agents.<role>`, else the default of the role."""
    r = _flowy(env, f"agents.{role}")
    if r.returncode == 0:
        settings = json.loads(r.stdout)
    elif f"agents.{role} not set" in r.stderr:
        settings = _default(role, env)
    else:
        raise ValueError(f"agents.{role}: {r.stderr.strip()}")
    provider = settings.get("provider") or ""
    model = settings.get("model")
    # codex and agy: an empty model is the CLI profile's default
    if not model and ("model" not in settings or provider not in ("codex", "agy")):
        model = flowy_agents.role_model_default(role, provider)
    return provider, model or "", settings.get("effort") or ""


def _design_settings(role, provider, model, effort):
    """The design reviewer must read PNGs: only the Claude CLI's Read tool shows an image to the model."""
    if provider == "claude":
        return provider, model, effort
    return "claude", flowy_agents.role_model_default(role, "claude"), ""


def reviewers(level):
    """The reviewer names of a review level; the workspace is FLOWY_WS or the cwd's."""
    names = ["reviewer"]
    if level != "fast":
        if _settings("second_reviewer", _workspace_env(None))[0] != "none":
            names.append("second")
        if level == "heavy":
            names.append("security")
    return names


FLOW_TIMEOUT, MAX_ACTIONS = 3600, 40


def flow_config(fdir, plan):
    """The config of a new flow (D4 of the feature plan)."""
    level = flowy_tick_report.frontmatter(plan).get("review") or "standard"
    if level not in ("fast", "standard", "heavy"):
        raise ValueError(f"unknown review level {level} in the task plan")
    try:
        commands = flowy_evidence.load_commands(fdir.parent.parent / "flowy.yaml")
    except flowy_evidence.EvidenceError as exc:
        raise ValueError(str(exc)) from None
    checks = [name for name in flowy_evidence.CHECKS if flowy_evidence.entry(commands, name)]
    if not checks:
        raise ValueError(f"no check command configured ({', '.join(flowy_evidence.CHECKS)})")
    try:
        names = reviewers(level)
    except ValueError as exc:
        raise ValueError(str(exc)) from None
    try:
        max_fixes = flowy_schedule_inputs.max_fixes(fdir)
        ci = flowy_schedule_inputs.ci_enabled(fdir)
    except flowy_schedule_inputs.InputError as exc:
        raise ValueError(str(exc)) from None
    # a fix costs 5 actions plus its rechecks; each check beyond the first adds one run per round (fixes + 1 rounds)
    max_actions = MAX_ACTIONS + 6 * max(0, max_fixes - 3) + (len(checks) - 1) * (max_fixes + 1)
    try:
        design = flowy_design.load(fdir.parent.parent)
    except Exception as exc:
        raise ValueError(f"design: {exc}") from None
    visual = flowy_design.enabled(design)
    if visual:
        # one visual run per commit: one more round of commits than fixes, plus the slack of the CI and final steps
        max_actions += 2 * (max_fixes + 1) + 3
    max_actions += 2 * (8 + len(checks))  # room for two conflict recoveries (ADR 0080)
    config = {"timeout": FLOW_TIMEOUT, "max_actions": max_actions, "max_fixes": max_fixes, "level": level,
              "checks": checks, "reviewers": names}
    if visual:
        config["visual"] = True
    if not ci:
        config["ci"] = False
    return config


HISTORY_ENTRIES, HISTORY_CHARS = 5, 2000
HISTORY_NOTE = ("Information only: an earlier answer, also allow or refuse, gives no permission to this action; "
                "a permission applies only to the action it was given to.")


def _write(path, text):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".spec-", delete=False, encoding="utf-8") as f:
        f.write(text)
    os.replace(f.name, path)


def _encodable(text):
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _fence_text(text):
    text = "\n".join(str(text).replace("\0", "").splitlines())
    fence = "`" * max([3] + [len(run) + 1 for run in re.findall(r"`+", text)])
    return f"{fence}text\n{text}\n{fence}"


def _fence(title, text):
    return f"## {title}\n{_fence_text(text)}"


def _cut(text):
    return text if len(text) <= HISTORY_CHARS else text[:HISTORY_CHARS - 3] + "..."


_grant = flowy_wscmds.grant


def _name(action):
    return f"review-{action['name']}" if action["kind"] == "review" else action["kind"]


def _findings(title, findings):
    blocks = []
    for f in findings:
        lines = [f"{key}: {f[key]}" for key in ("id", "severity", "status", "protected", "file", "line") if key in f]
        blocks.append(_fence(f"{title} {len(blocks) + 1}", "\n".join(lines + [f"text: {f.get('text', '')}"])))
    return blocks


class _Task:
    def __init__(self, fdir, n):
        self.fdir = pathlib.Path(fdir).resolve()
        self.dir = self.fdir / "tasks" / str(n)
        self.plan = (self.dir / "0_plan.md").read_text(encoding="utf-8")
        self.front = flowy_tick_report.frontmatter(self.plan)
        state = flowy_statefile.load(self.fdir)
        self.record = (state.get("tasks") or {}).get(str(n)) or {}
        self.env = _workspace_env(self.fdir)

    def repo(self):
        r = _flowy(self.env, "repo")
        if r.returncode:
            raise ValueError(f"no repo for the workspace: {r.stderr.strip()}")
        return r.stdout.strip()

    def design(self):
        """The workspace's `design` section, or None."""
        r = _flowy(self.env, "dir")
        if r.returncode:
            return None
        return flowy_design.load(pathlib.Path(r.stdout.strip()))

    def worktree(self):
        path = self.record.get("worktree")
        return path if path and os.path.isdir(path) else None

    def commands(self):
        """(test_one, build, permissions, commands) of the workspace's flowy.yaml; read once per task object,
        so the allow list and the brief of one launch come from the same snapshot."""
        if getattr(self, "_commands", None) is None:
            self._commands = self._read_commands()
        return self._commands

    def _read_commands(self):
        r = _flowy(self.env, "dir")
        path = pathlib.Path(r.stdout.strip()) / "flowy.yaml"
        if r.returncode or not path.is_file():
            raise ValueError(f"no flowy.yaml for the workspace: {r.stderr.strip()}")
        y = subprocess.run(["yq", "-o=json", ".", str(path)], capture_output=True, text=True)
        if y.returncode:
            raise ValueError(f"cannot read {path}: {y.stderr.strip()}")
        cfg = json.loads(y.stdout) or {}
        commands = cfg.get("commands") or {}
        test_one, build = (flowy_evidence.entry(commands, step) for step in ("test_one", "build"))
        return (test_one.get("pkgs") or test_one.get("run") or "",
                build.get("run") or build.get("pkgs") or "", cfg.get("permissions") or {}, commands)

    def allow(self, profile):
        _, build, permissions, commands = self.commands()
        allow = PROFILES[profile] + list(permissions.get(profile) or [])
        extra = flowy_wscmds.test_grants(commands, profile)
        if profile == "implementer" and build:
            extra.append(_grant(build))
        return allow + [g for i, g in enumerate(extra) if g and g not in allow and g not in extra[:i]]

    def range(self):
        base = self.record.get("base") or self.front.get("base") or "main"
        r = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"origin/{base}"], cwd=self.worktree(),
                           capture_output=True)
        return f"{'origin/' if r.returncode == 0 else ''}{base}...HEAD"

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.worktree(), capture_output=True, text=True)

    def head(self):
        r = self.git("rev-parse", "--verify", "--quiet", "HEAD") if self.worktree() else None
        return r.stdout.strip() if r and r.returncode == 0 else ""

    def events(self, *kinds):
        return [row for row in flowy_events.read_events(self.fdir)
                if str(row.get("task")) == self.dir.name and row.get("type") in kinds]

    def spec_name(self, action_id):
        try:
            return json.loads((self.dir / ".run" / "specs" / f"{action_id}.json").read_text()).get("name")
        except (OSError, ValueError):
            return None

    def reviewed(self, name):
        """The HEAD of this reviewer's latest finished review of an earlier commit, else None."""
        head = self.head()
        for row in reversed(self.events("review-done")):
            action_id = row.get("action")
            if self.spec_name(action_id) != f"review-{name}":
                continue
            try:
                sha = (self.dir / ".run" / "specs" / f"{action_id}.head").read_text().strip()
            except OSError:
                continue
            if sha != head and self.git("merge-base", "--is-ancestor", sha, "HEAD").returncode == 0:
                return sha
        return None

    def question(self, action):
        """The latest question, block or failure that an earlier action of this step reported."""
        for row in reversed(self.events("question", "blocked", "step-failed")):
            if self.spec_name(row.get("action")) == _name(action):
                return row
        return None

    def history(self, action):
        """Earlier (question, answer, who) entries of the task: the last HISTORY_ENTRIES, oldest first."""
        asked = {}  # asking action id -> {"row", "text", "answer": (position, text, who) or None}; last row wins
        for pos, row in enumerate(self.events("question", "blocked", "step-failed", "answered", "decided")):
            data, aid = row.get("data"), row.get("action")
            if not isinstance(data, dict) or not isinstance(aid, str):
                continue
            kind = row.get("type")
            if kind in ("question", "blocked", "step-failed"):
                text = data.get("text")
                if isinstance(text, str) and text.strip() and _encodable(text):
                    asked.pop(aid, None)
                    asked[aid] = {"row": row, "text": text, "answer": None}
                continue
            answer = data.get("answer")
            if not isinstance(answer, str) or not answer.strip() or not _encodable(answer):
                continue
            if kind == "answered":
                if aid in asked and (asked[aid]["answer"] or (0, 0, ""))[2] != "decider":
                    asked[aid]["answer"] = (pos, answer, "developer")
            elif data.get("decision") == "plan":
                target = next((q for q in asked.values() if f"{q['row'].get('id')}.0" == aid
                               and q["answer"] and q["answer"][2] == "developer"), None)
                if target is None:
                    target = next((q for q in reversed(list(asked.values())) if q["answer"] is None), None)
                if target is not None:
                    target["answer"] = (pos, answer, "decider")
        current = self.question(action)
        entries = sorted((q["answer"][0], q) for q in asked.values() if q["answer"])
        out = []
        for _, q in entries:
            _, answer, who = q["answer"]
            if current is not None and q["row"] == current and answer == action.get("answer"):
                continue
            out.append((_cut(q["text"]), _cut(answer), who))
        return out[-HISTORY_ENTRIES:]

    def event(self, action, kind):
        """The data of the event that scheduled the action, else of the latest event of that type."""
        found = {}
        for row in self.events(kind):
            found = row.get("data") or {}
            if row.get("id") == action["id"].rsplit(".", 1)[0]:
                break
        return found

    def log_tail(self, name):
        pattern = re.compile(rf"{re.escape(name)}-\d+\.log")
        logs = [p for p in (self.dir / "validate" / "logs").glob("*.log") if pattern.fullmatch(p.name)]
        if not logs:
            return None, ""
        path = max(logs, key=lambda p: p.stat().st_mtime)
        text = path.read_text(encoding="utf-8", errors="replace")
        return path, "\n".join(text.splitlines()[-LOG_LINES:])[-LOG_CHARS:]


def _role(task, action, flow):
    """(role, allow profile; None for the decider)."""
    kind = action["kind"]
    if kind in ("tests", "implement"):
        return "implementer", "implementer"
    if kind == "fix":
        second = action.get("issues") and flow.get("round", 0) >= 2
        return "escalation" if second else "fixer", "fixer"
    if kind == "pr-fix":
        return ("escalation" if action.get("escalate") else "fixer"), "fixer"
    if kind == "review":
        name = action["name"]
        if name == "second":
            return "second_reviewer", "reviewer"
        if name == "security" or task.front.get("review") == "heavy":
            return "reviewer_heavy", "reviewer"
        if name not in ("reviewer", "design"):
            raise ValueError(f"unknown reviewer {name}")
        return "code_reviewer", "reviewer"
    if kind == "verify":
        return "verifier", "reviewer"
    return "decider", None


def _template(action):
    kind = action["kind"]
    text = (BRIEFS / f"{kind}.md").read_text(encoding="utf-8")
    if kind == "decider":
        question = action["question"]
        if question not in DECISIONS:
            raise ValueError(f"unknown question {question}")
        return text.replace("{{ALLOWED}}", ", ".join(DECISIONS[question]))
    if kind == "review":
        head, *sections = text.split("\n## ")
        sections = {s.partition("\n")[0]: s for s in sections}
        parts = [head, "## " + sections[f"Lens: {action['name']}"]]
        if action.get("delta") or action.get("prior"):
            parts.append("## " + sections["Delta"])
        token = hashlib.sha1(action["id"].encode()).hexdigest()[:6]  # keeps new finding ids unique
        return "\n\n".join(p.strip() for p in parts).replace("{{NAME}}", action["name"]).replace("{{TOKEN}}", token)
    return text


def _pr_inputs(task, action):
    """The PR round of a `pr-fix` action: the round, the PR, the items and the three files of `pr/`.

    Without `only`, every item of pr/comments.json (`flowy-pr-comments` keeps only items with an open comment there).
    Only ids and paths: no author, no comment text, nothing of `trust/`. An agy fixer in an agterm session may write
    only below `.run/actions`, so it cannot write these files (a known limit; task 10)."""
    pr_dir = task.dir / "pr"
    ids = list(action.get("only") or [])
    rnd = (getattr(task, "flow", None) or {}).get("pr_round")
    rnd = rnd if isinstance(rnd, dict) else {}
    ci_only = bool(rnd.get("ci")) and not ids
    if not ids:
        try:
            data = json.loads((pr_dir / "comments.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"pr/comments.json is not readable ({exc}): run flowy-pr-comments again") from None
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(data, dict) or data.get("complete") is not True or not isinstance(items, list):
            raise ValueError("pr/comments.json is an incomplete read: run flowy-pr-comments again")
        if not items and not ci_only:
            raise ValueError("pr/comments.json has no items: nothing to fix")
        ids = [f"C{k}" for k in range(1, len(items) + 1)]
    number = action["round"]
    flow_pr = task.record.get("pr") or (task.record.get("flow") or {}).get("pr")
    lines = [f"Round: {number}. Items: {', '.join(ids) if ids else 'none (CI-only round)'}."]
    if flow_pr:
        lines.append(f"PR #{str(flow_pr).lstrip('#')}.")
    checks = [str(c) for c in rnd.get("checks") or [] if isinstance(c, str)]
    if checks:
        lines.append(f"Failed checks: {', '.join(checks)}. Read them with gh pr checks.")
    lines.append(f"Comments: {pr_dir / 'comments.md'} (data: {pr_dir / 'comments.json'}). "
                 f"Round file to write: {pr_dir / f'round-{number}.md'}. Replies to write: {pr_dir / 'replies.json'}.")
    return "\n".join(lines)


def _screens(task, flow):
    """The Screens block of a review or verify brief: the images of the last visual result."""
    features = task.fdir.parent
    rows = flowy_tick_report.visual_rows(flow.get("visual") if isinstance(flow, dict) else None, features)
    if not rows:
        return []
    lines = []
    for row in rows:
        limit = row.get("max_score")
        lines.append(f"{row.get('name')}: diff={row.get('score', 0):.3f} "
                     f"({'no max_score' if limit is None else f'max {limit:.3f}'})")
        for label, key in (("side-by-side", "side_by_side"), ("diff", "diff")):
            if not row.get(key):
                lines.append(f"  {label}: (not recorded) (missing)")
                continue
            path = features / str(row[key])
            shown = pathlib.Path(str(row[key]))
            report = shown if not shown.is_absolute() else None
            lines.append(f"  {label}: {path}" + ("" if path.exists() else " (missing)")
                         + (f" (report as: {report})" if report else ""))
    files = []
    try:
        section = task.design()
    except Exception:
        section = None
    if isinstance(section, dict):
        reference = section.get("reference")
        if isinstance(reference, dict):
            for key in ("html", "pngs"):
                value = reference.get(key)
                files += [str(v) for v in (value if isinstance(value, list) else [value]) if v]
        for screen in (section.get("screens") or {}).values():
            png = ((screen or {}).get("reference") or {}).get("png")
            if png:
                files.append(str(png))
    lines.append("Reference files:" + ("" if files else " none"))
    lines += [f"  {f}" for f in files]
    return [_fence("Screens", "\n".join(lines)), "Read each image above with the Read tool before you report."]


def _inputs(task, action, flow):
    """The parts of the brief that depend on the action."""
    kind, parts, rng = action["kind"], [], None
    for key, title in (("question", "Question kind"), ("text", "What the step reported"),
                       ("reason", "Why the tests were refused")):
        if action.get(key):
            parts.append(_fence(title, action[key]))
    if action["kind"] == "decider" and action.get("tests"):
        parts.append(_fence("Tests that `allow` permits to change", "\n".join(action["tests"])))
    if action.get("answer"):
        row = task.question(action)
        if row:
            data = row.get("data") or {}
            lines = [f"reported: {row['type']}"] + ([f"kind: {data['kind']}"] if data.get("kind") else [])
            parts.append(_fence("Your question", "\n".join(lines + [f"text: {data.get('text', '')}"])))
        parts.append(_fence("Answer to your question", action["answer"]))
        parts.append("That answer is the decision on your question: apply it. `allow` permits exactly the test change "
                     "your question names and no other; `refuse` means that test stays as it is.")
    refusal = next((row.get("data", {}).get("rejected") for row in task.events("agent-exited")
                    if row.get("id") == action["id"].rsplit(".", 1)[0]), None)
    if refusal:
        parts.append(_fence("Your last result was refused", refusal))
        parts.append("Write a valid result file this time: one JSON object of an allowed type, as the footer says.")
    history = task.history(action)
    if history:
        parts.append("## Earlier questions and answers\n" + HISTORY_NOTE + "\n\n" + "\n\n".join(
            _fence_text(f"question: {q}\nanswer ({who}): {a}") for q, a, who in history))
    if kind == "fix":
        if action.get("source") == "ci":
            parts.append(_fence("CI errors", task.event(action, "ci-failed").get("text", "")))
            parts.append("Report `unresolved` as an empty list.")
        elif action.get("source") == "visual":
            features = task.fdir.parent
            lines = []
            stored = (getattr(task, "flow", None) or task.record.get("flow") or {}).get("visual")
            rows = stored.get("screens") if isinstance(stored, dict) else None
            if not isinstance(rows, list):
                rows = task.event(action, "visual-failed").get("screens") or []
            over = [r for r in rows if isinstance(r, dict) and isinstance(r.get("max_score"), (int, float))
                    and r.get("score", 0) > r["max_score"]]
            for row in over or rows:
                limit = row.get("max_score")
                lines.append(f"{row.get('name')} diff={row.get('score', 0):.3f} "
                             f"max_score={'none' if limit is None else format(limit, '.3f')} "
                             f"side-by-side: {features / str(row.get('side_by_side'))} "
                             f"diff: {features / str(row.get('diff'))}")
            parts.append(_fence("Screens above max_score", "\n".join(lines)))
            parts.append("Make the app match the reference images; do not change the reference. "
                         "Report `unresolved` as an empty list.")
        elif action.get("source") == "conflict":
            files = [f for f in action.get("files") or [] if isinstance(f, str)]
            parts.append(_fence("Conflicted files", "\n".join(files)))
            parts.append("The base branch is merged into the task branch and the merge is open in the worktree. "
                         "Resolve every conflict keeping both sides' intent; edit only these files unless a check "
                         "needs more. Remove every conflict marker. Do not run git add, commit or merge. "
                         "Report `unresolved` as an empty list.")
        elif action.get("source") == "signoff":
            features = task.fdir.parent
            parts.append(_fence("The developer's sign-off notes", action.get("note", "")))
            stored = (getattr(task, "flow", None) or task.record.get("flow") or {}).get("visual")
            rows = flowy_tick_report.visual_rows(stored, features)  # reads report.json when the payload was trimmed
            lines = [f"{r.get('name')} side-by-side: {features / str(r.get('side_by_side'))}"
                     for r in rows or [] if isinstance(r, dict) and r.get("side_by_side")]
            parts.append(_fence("Screens", "\n".join(lines)))
            parts.append(f"All screens: {task.dir / 'visual.md'}")
            parts.append("Report `unresolved` as an empty list.")
        elif "issues" in action:
            parts += _findings("Finding", action["issues"])
            parts.append(FIX_ISSUES)
            if action.get("minors"):
                parts += _findings("Minor finding", action["minors"])
                parts.append(FIX_MINORS)
        else:
            failed = action.get("failures") or []
            parts.append(_fence("Failed checks", ", ".join(failed)))
            for name in failed:
                path, tail = task.log_tail(name)
                if tail:
                    parts.append(_fence(f"End of the {name} log ({path})", tail))
            parts.append("Report `unresolved` as an empty list.")
    if kind == "pr-fix":
        parts.append(_pr_inputs(task, action))
    if kind == "verify":
        parts += _findings("Finding", action["findings"])
    if kind == "review":
        parts += _findings("Earlier finding", action.get("prior") or [])
    if kind in ("review", "verify"):
        parts += _screens(task, flow)
        rng, label = task.range(), ""
        if kind == "review" and (action.get("delta") or action.get("prior")):
            sha = task.reviewed(action["name"])
            if sha:
                rng = f"{sha}..HEAD"
            else:
                label = " (full range: no reviewed commit recorded)"
        parts.append(f"Diff under review{label}: `git diff {rng}`")
    if kind in ("tests", "implement", "fix", "pr-fix"):
        build = task.commands()[1]
        if build and kind == "implement":
            parts.append(f"Build with: `{build}`")
    return parts, rng if kind == "review" else None


def _brief(task, action, flow):
    inputs, rng = _inputs(task, action, flow)
    parts = [_template(action).strip(), *inputs]
    try:
        specs = (task.fdir / "0_specs.md").read_text(encoding="utf-8")
    except FileNotFoundError:
        specs = ""
    criteria = flowy_scope.section(specs, "Acceptance criteria").strip()
    if criteria:
        parts.append(f"## Acceptance criteria of the feature\n{criteria}")
    parts.append(f"## Task plan ({task.dir / '0_plan.md'})\n{task.plan.strip()}")
    if action["kind"] in ("tests", "implement", "fix", "pr-fix"):
        lines = flowy_wscmds.test_lines(task.commands()[3])  # last, after the plan, where the agent reads it again
        if lines:
            parts.append("\n".join(lines))
    text = "\n".join("\n\n".join(parts).replace("\0", "").splitlines())
    # the launcher refuses an OUTPUT: line; an adapter reads RANGE: and ACCEPTED: lines, so only ours may stand
    text = re.sub(r"(?m)^(OUTPUT|RANGE|ACCEPTED):", r"  \1:", text) + "\n"
    return f"RANGE: {rng}\n\n{text}" if rng else text


def build_spec(fdir, n, action, flow, agterm=False):
    """Write the brief and the spec of the action once; returns the spec."""
    kind = action["kind"]
    if kind not in SCRIPT_KINDS + AGENT_KINDS:
        raise ValueError(f"unknown action kind {kind}")
    task = _Task(fdir, n)
    task.flow = flow if isinstance(flow, dict) else {}
    folder = task.dir / ".run" / "specs"
    path = folder / f"{action['id']}.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    brief = None
    if kind in SCRIPT_KINDS:
        cwd = task.repo() if kind == "branch" else task.worktree()
        argv = [*script_argv(HERE / "flowy-tick-step"), kind, "--task-dir", str(task.dir)]
        if kind == "check":
            argv += ["--name", action["name"]]
            if action.get("targeted"):
                argv.append("--targeted")
        if kind == "merge-base" and action.get("conclude"):
            argv.append("--conclude")
        spec = {"argv": argv, "cwd": cwd}
    else:
        role, profile = _role(task, action, flow)
        provider, model, effort = _settings(role, task.env)
        if kind == "review" and action["name"] == "design":
            provider, model, effort = _design_settings(role, provider, model, effort)
        if provider == "none":
            raise ValueError(f"role {role} is disabled (provider none)")
        if kind == "pr-fix" and provider == "agy" and agterm:
            raise ValueError("pr-fix cannot run on agy in an agterm session: an agy fixer there may write only below "
                             ".run/actions, not pr/round-<k>.md and pr/replies.json (known limit; task 10)")
        allow = (task.allow(profile) if profile else list(_READ)) if provider == "claude" else []
        cwd = task.worktree() or (task.repo() if kind == "decider" else None)
        brief = folder / f"{action['id']}.md"
        spec = {"provider": provider, "model": model, "effort": effort, "brief": str(brief), "allow": allow,
                "cwd": cwd, "role": role, "name": _name(action)}
    spec["kind"] = kind
    spec["attempt"] = flow.get("attempt", 0)
    if kind == "fix":  # what the fix answers: a failed check, review findings or CI (the page's Validate/Fix stage)
        spec["source"] = action.get("source") or ("review" if action.get("issues") else "check")
    if agterm and spec.get("provider") != "openai":  # a child keeps OPENAI_API_KEY, a session does not
        spec["agterm"] = True
    if not spec["cwd"]:
        raise ValueError("no worktree recorded for the task")
    text = None if brief is None else _brief(task, action, flow)
    folder.mkdir(parents=True, exist_ok=True)
    if kind == "review" and task.head():
        _write(folder / f"{action['id']}.head", task.head() + "\n")  # where a later delta round starts
    if text is not None:
        _write(brief, text)
    _write(path, json.dumps(spec, indent=2) + "\n")  # last: it marks the pair complete
    return spec


def ensure_worktree(fdir, n):
    """Run `flowy-task-step worktree --continue`; returns (path, note or None), raises ValueError when it refuses.

    The action variables are dropped: a state write from an action is refused otherwise."""
    fdir = pathlib.Path(fdir)
    argv = [*script_argv(HERE / "flowy-task-step"), "worktree", "--task-dir", str(fdir / "tasks" / str(n)),
            "--continue"]
    env = {k: v for k, v in os.environ.items() if k not in ("FLOWY_RESULT", "FLOWY_AGENT_SESSION", "AGTERM_SESSION_ID")}
    try:
        r = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=900, env=env)
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise ValueError(f"flowy-task-step worktree failed: {exc}") from None
    out = [line for line in r.stdout.splitlines() if line.strip()]
    err = [line for line in r.stderr.splitlines() if line.strip()]
    if out and out[0].startswith("WORKTREE-BLOCKED"):
        text = out[0][len("WORKTREE-BLOCKED"):].strip()
        if len(out) > 1:
            text = out[1].strip()  # the detail line of the block
        raise ValueError(text or (err[-1] if err else "flowy-task-step worktree refused"))
    if r.returncode:
        raise ValueError(f"flowy-task-step worktree failed: {(err or out or [f'exit {r.returncode}'])[-1]}")
    return (out[-1] if out else ""), (err[0] if err else None)
