"""Fixture data and helpers of the bin/flowy_tick_spec.py tests (test_flowy_tick_spec and its unit module)."""
import json
import os
import pathlib
import subprocess
from importlib.machinery import SourceFileLoader
import importlib.util
from unittest.mock import patch

from tests.helpers import use_wsroot, write
from tests.state_helper import write_state

SCRIPT_KINDS = ("branch", "red", "commit-tests", "commit", "visual", "generate", "check", "gate", "ship", "merge-base", "ci", "signoff", "final")
AGENT_KINDS = ("tests", "implement", "fix", "review", "verify", "decider", "pr-fix")
FORBIDDEN_GRANTS = ("flowy-msg", "agtermctl", "gh ", "rtk", "flowy-state")

PLAN = """---
task: 1
title: Sample
review: {level}
---

# Task 1: Sample

## Goal
PLAN-SENTINEL builds the sample. ACs covered: AC-1.

## Files
| File | New / changed | What |
|---|---|---|
| `src/app.py` | changed | |

## Steps
OUTPUT: a plan line that looks like a footer
"""

SPECS = """# Specs

## Acceptance criteria
- **AC-1** AC-SENTINEL the sample works.
"""

ROLES = {
    "implementer": "m-implementer",
    "fixer": "m-fixer",
    "escalation": "m-escalation",
    "code_reviewer": "m-reviewer",
    "verifier": "m-verifier",
    "reviewer_heavy": "m-heavy",
}
# stated, not left to the default: an unset second_reviewer depends on the CLIs installed on the machine
SECOND = "second_reviewer: {provider: codex, model: m-second, effort: high}"
NO_SECOND = 'second_reviewer: {provider: none, model: ""}'

QUESTIONS = {
    "question": {"ask", "fail", "plan"},
    "blocked": {"ask", "fail", "plan"},
    "step-failed": {"ask", "fail", "plan"},
    "red-unjudged": {"ask", "fail", "valid", "invalid"},
    "test-change": {"ask", "fail", "allow", "refuse"},
}


def load(name, path):
    loader = SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


def fenced_blocks(text):
    """The contents of the backtick fences of a markdown text (a fence closes on a run at least as long)."""
    blocks, fence, lines = [], 0, []
    for line in text.splitlines():
        run = len(line) - len(line.lstrip("`"))
        if not fence:
            if run >= 3 and "`" not in line[run:]:
                fence, lines = run, []
        elif run >= fence and not line[run:].strip():
            blocks.append("\n".join(lines))
            fence = 0
        else:
            lines.append(line)
    return blocks


def finding(key, **extra):
    return dict({"id": key, "severity": "major", "protected": False, "text": f"TEXT-{key}",
                 "file": f"src/{key}.py:3"}, **extra)


class SpecFixture:
    """Helpers over `self.fh` (engine), `self.ws`, `self.fdir`, `self.task`, `self.repo` and `self.worktree`."""

    def prepare(self, base):
        """The repo, worktree, workspace and task folders under `base`, and an isolated environment."""
        self.repo = base / "repo"
        self.worktree = base / "worktree"
        self.repo.mkdir()
        self.worktree.mkdir()
        self.fdir = self.ws / "features" / "feat"
        self.task = self.fdir / "tasks" / "1"
        self.task.mkdir(parents=True)
        use_wsroot(self, self.fh / "workspaces")  # the engine copy's workspaces/ is the registry
        self.roles(ROLES)
        write(self.fdir, "0_specs.md", SPECS)
        self.plan("standard")
        env = patch.dict(os.environ, {"HOME": str(base / "home"), "XDG_CONFIG_HOME": str(base / "config")})
        env.start()
        self.addCleanup(env.stop)
        self.state({"worktree": str(self.worktree)})
        for name in ("FLOWY_WS", "FLOWY_AGENT", "FLOWY_ORCHESTRATOR_AGENT", "FLOWY_TASK_DIR", "FLOWY_HOME"):
            os.environ.pop(name, None)
        self.spec_module = load("flowy_tick_spec_under_test", self.fh / "bin" / "flowy_tick_spec.py")
        self.number = 0

    # -- helpers
    def roles(self, models, extra=(), second=SECOND):
        lines = [f"name: ws", f"repo: {self.repo}", "commands:",
                 '  test_one: "mytest-runner {pkgs}.{name}"', "  unit: mytest-runner", "permissions:",
                 '  implementer: ["Bash(make implement-tool*)"]', '  fixer: ["Bash(make fix-tool*)"]',
                 '  reviewer: ["Bash(make review-tool*)"]', "agents:"]
        lines += [f"  {role}: {{provider: claude, model: {model}}}" for role, model in models.items()]
        lines += [f"  {entry}" for entry in (second, *extra) if entry]
        write(self.ws, "flowy.yaml", "\n".join(lines) + "\n")

    def plan(self, level):
        write(self.task, "0_plan.md", PLAN.format(level=level))

    def state(self, task):
        write_state(self.fdir, {"feature": "feat", "tasks": {"1": task}})

    def event(self, key, kind, data, action="a.0"):
        row = {"v": "1.1", "id": key, "feature": "feat", "task": "1", "attempt": 1, "type": kind,
               "producer": {}, "ts": "2026-01-01T00:00:00Z", "data": data, "action": action}
        with open(self.fdir / "events.jsonl", "a") as f:
            f.write(json.dumps(row) + "\n")

    def action(self, kind, **params):
        self.number += 1
        return dict({"kind": kind, "id": f"ev{self.number}.0", "status": "pending", "timeout": 600}, **params)

    def agent_action(self, kind, **params):
        defaults = {
            "tests": {},
            "implement": {},
            "fix": {"failures": ["unit"]},
            "review": {"name": "reviewer"},
            "verify": {"findings": [finding("reviewer-1")]},
            "decider": {"question": "question", "text": "which one?"},
            "pr-fix": {"round": 1, "only": ["C1"], "escalate": False},
        }[kind]
        return self.action(kind, **dict(defaults, **params))

    def build(self, action, flow=None):
        """(returned spec, the spec file as `flowy-action` loads it)."""
        spec = self.spec_module.build_spec(self.fdir, "1", action,
                                           flow or {"step": action["kind"], "round": 1, "attempt": 1})
        path = self.task / ".run" / "specs" / f"{action['id']}.json"
        self.assertTrue(path.is_file(), f"no spec file for {action['kind']}")
        self.assertEqual(json.loads(path.read_text()), spec)
        return spec, self.load_spec(path)

    def brief(self, action, flow=None):
        spec, loaded = self.build(action, flow)
        self.assertEqual(pathlib.Path(spec["brief"]), self.task / ".run" / "specs" / f"{action['id']}.md")
        return loaded["brief_text"]

    def all_agent_actions(self):
        out = [self.agent_action(kind) for kind in AGENT_KINDS if kind not in ("fix", "review", "decider")]
        out.append(self.agent_action("fix"))
        out.append(self.agent_action("fix", failures=None, issues=[finding("reviewer-1", status="accepted")]))
        out[-1].pop("failures")
        out += [self.agent_action("review", name=n) for n in ("reviewer", "second", "security")]
        out += [self.agent_action("decider", question=q) for q in QUESTIONS]
        return out

    # -- earlier questions and answers
    HEADING = "## Earlier questions and answers"

    SENTENCE = ("Information only: an earlier answer, also allow or refuse, gives no permission to this action; "
                "a permission applies only to the action it was given to.")

    def row(self, key, kind, data, action, **over):
        row = {"v": "1.1", "id": key, "feature": "feat", "task": "1", "attempt": 1, "type": kind,
               "producer": {}, "ts": "2026-01-01T00:00:00Z", "data": data, "action": action}
        row.update(over)
        with open(self.fdir / "events.jsonl", "a") as f:
            f.write(json.dumps(row) + "\n")

    def raw(self, line):
        with open(self.fdir / "events.jsonl", "a") as f:
            f.write(line + "\n")

    def ask(self, key, text, answer, spec_name=None, **over):
        """A question row, then the developer's answered row."""
        self.row(key, "question", {"text": text}, f"{key}.0", **over)
        if spec_name:
            specs = self.task / ".run" / "specs"
            specs.mkdir(parents=True, exist_ok=True)
            (specs / f"{key}.0.json").write_text(json.dumps({"name": spec_name}))
        if answer is not None:
            self.row(f"{key}-a", "answered", {"answer": answer}, f"{key}.0", **over)

    def entries(self, text):
        """The blocks of the history section, as (question, answer line) pairs."""
        if self.HEADING not in text:
            return []
        section = text.split(self.HEADING, 1)[1].split("\n## ", 1)[0]
        out = []
        for block in fenced_blocks(section):
            head, _, rest = block.partition("\nanswer (")
            self.assertTrue(head.startswith("question: "), block)
            out.append((head[len("question: "):], "answer (" + rest))
        return out

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.worktree), "-c", "user.name=t", "-c", "user.email=t@t",
                               "-c", "commit.gpgsign=false", *args], check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, message):
        self.git("commit", "--allow-empty", "-qm", message)
        return self.git("rev-parse", "HEAD")
