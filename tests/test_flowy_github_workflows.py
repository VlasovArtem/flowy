"""GitHub workflow prompts and callers: commands go through `flowy gh`, permissions match, docs explain credentials."""
import fnmatch
import pathlib
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest

from tests import test_flowy_github as tg
from tests.helpers import BIN, copy_tree, ROOT, write
from tests.test_flowy_spawn import HAS_YQ, make_env

FLOWY = "~/git/flowy/bin/flowy"
RAW_GH = re.compile(r"(?<![\w./-])(?<!flowy )gh (pr|issue|repo|api|auth)\b")
# `flowy gh <resource> <verb>` as an executable example in prompt text
WORKFLOW_CMD = re.compile(r"~/git/flowy/bin/flowy gh ((?:--task-dir \S+ )?)(pr|issue|repo|api)( [a-z]+)?")


def text(rel):
    return (ROOT / rel).read_text()


class TemplaterWorkspaceTest(tg.GhBase):
    # 1
    def test_templater_reads_pr_in_task_workspace(self):
        doc = text("skills/flowy-templater/SKILL.md")
        m = re.search(r"~/git/flowy/bin/flowy gh --task-dir <task-dir> pr view <[^>]+>[^`]*", doc)
        self.assertIsNotNone(m, "templater must read the PR with `flowy gh --task-dir <task-dir> pr view ...`")
        cmd = m.group(0)
        self.assertNotRegex(cmd.split("pr view", 1)[0], r"-R|--repo", "the verb must follow --task-dir")
        self.assertIn("--json files", cmd)
        # a foreign checkout and a task of another workspace, both with PR 7
        foreign, owner = self.repo("foreign"), self.repo("owner")
        self.ws("foreign", foreign)
        owner_ws = self.ws("owner", owner)
        task = self.task(owner_ws)
        url = "https://github.com/o/owner/pull/7"
        argv = shlex.split(
            cmd.replace(FLOWY, str(self.home / "bin" / "flowy")).replace("<task-dir>", str(task)).replace(
                "<n>", "7").replace("<pr-url>", url).replace("<pr>", url).replace("<url>", url))
        self.assertEqual(argv[1:2], ["gh"])
        self.assertIn("--task-dir", argv)
        r = subprocess.run(argv, cwd=foreign, env=self.env(), capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        last = self.calls()[-1]
        self.assertEqual(last["token"], "tok-owner-1")  # the task owner's credential, not the checkout's
        self.assertEqual(last["cwd"], str(foreign))
        self.assertIn(url, last["args"])  # the saved PR target, not number 7 of the foreign checkout
        self.assertNotIn("tok-foreign-1", [c["token"] for c in self.calls()])

    def test_task_context_alone_does_not_retarget_a_bare_number(self):
        foreign, owner = self.repo("foreign"), self.repo("owner")
        self.ws("foreign", foreign)
        owner_ws = self.ws("owner", owner)
        task = self.task(owner_ws)
        r = self.gh(foreign, "--task-dir", str(task), "pr", "view", "7", "--json", "files")
        self.assertEqual(r.returncode, 0, r.stderr)
        # the credential follows the task, the target repo is still the caller's checkout: no -R was injected
        last = self.calls()[-1]
        self.assertEqual(last["token"], "tok-owner-1")
        self.assertEqual(last["args"], ["pr", "view", "7", "--json", "files"])
        # and the prompt says so
        doc = text("skills/flowy-templater/SKILL.md")
        self.assertRegex(doc, r"(?i)saved PR (URL|target)")
        self.assertRegex(doc, r"(?i)recorded (service )?repo")


def reviewer_and_coordinator_rules():
    """The actual --allowedTools of a dry-run reviewer and coordinator launch with Flowy absent from PATH."""
    tmp = tempfile.TemporaryDirectory()
    base = pathlib.Path(tmp.name).resolve()
    fh = base / "flowy"
    copy_tree(BIN, fh / "bin")
    copy_tree(ROOT / "adapters", fh / "adapters")
    shutil.copy2(ROOT / "pricing.json", fh / "pricing.json")
    repo = base / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    ws = fh / "workspaces" / "ws"
    write(ws, "flowy.yaml", f"repo: {repo}\n")
    task = ws / "features" / "feat" / "tasks" / "1"
    task.mkdir(parents=True)
    brief = write(task, "brief.md", "x\n")
    (base / "home").mkdir()
    env = make_env(base / "stubs", base / "home",
                   {"FLOWY_RUNTIME": "harness", "FLOWY_WS": "ws", "FLOWY_TASK_DIR": str(task)})
    out = {}
    for prof in ("reviewer", "coordinator"):
        r = subprocess.run([str(fh / "bin" / "flowy-spawn"), "--headless", "--dry-run", "--name", "feat#1",
                            "--step", "task-reviewer", "--profile", prof, "--model", "claude-sonnet-5-5",
                            "--brief", str(brief)], cwd=repo, env=env, capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        line = next(ln for ln in r.stdout.splitlines() if "--allowedTools" in ln)
        argv = shlex.split(line)
        out[prof] = argv[argv.index("--allowedTools") + 1:]
    return tmp, fh, out


def allowed(rules, command):
    for rule in rules:
        if rule.startswith("Bash(") and rule.endswith(")") and fnmatch.fnmatchcase(command, rule[5:-1]):
            return True
    return False


@unittest.skipUnless(HAS_YQ, "yq is required")
class PermissionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp, cls.fh, cls.rules = reviewer_and_coordinator_rules()
        cls.addClassCleanup(cls.tmp.cleanup)

    def q(self, command):
        return command.replace("~/git/flowy", str(self.fh))

    # 3
    def test_companion_permissions_match_workflow_commands_without_path(self):
        reviewer, coord = self.rules["reviewer"], self.rules["coordinator"]
        reads = ("pr view 5 --json title", "pr list --state open", "pr checks 5", "issue view 3", "issue list",
                 "repo view")
        for spelling in ("~/git/flowy/bin/flowy gh", "flowy gh", "rtk ~/git/flowy/bin/flowy gh", "rtk flowy gh"):
            for read in reads:
                with self.subTest(role="reviewer", cmd=f"{spelling} {read}"):
                    self.assertTrue(allowed(reviewer, self.q(f"{spelling} {read}")))
        # every read example in the reviewer and explorer prompts is preapproved for the reviewer
        for rel in ("agents/plan-reviewer.md", "agents/code-reviewer.md", "agents/verifier.md", "agents/explorer.md"):
            found = [m.group(0) for m in WORKFLOW_CMD.finditer(text(rel))]
            self.assertTrue(found, f"{rel} has no `flowy gh` example")
            for cmd in found:
                with self.subTest(file=rel, cmd=cmd):
                    self.assertTrue(allowed(reviewer, self.q(cmd.strip() + " 1")), cmd)
        # the coordinator reaches the qualified wrapper (installed path) for every spelling the prompts use
        for rel in ("skills/flowy-feature/SKILL.md", "skills/flowy-feature/planning.md", "skills/flowy-feature/running.md",
                    "skills/flowy-pr-fixer/SKILL.md", "skills/flowy-templater/SKILL.md", "skills/flowy-feature/forms/state.md"):
            for m in WORKFLOW_CMD.finditer(text(rel)):
                with self.subTest(file=rel, cmd=m.group(0)):
                    self.assertTrue(allowed(coord, self.q(m.group(0).strip() + " 1")), m.group(0))
        # writes, auth and extensions get no new automatic approval for the reviewer
        for cmd in ("flowy gh pr create", "flowy gh pr comment 1", "flowy gh pr merge 1", "flowy gh issue create",
                    "flowy gh auth login", "flowy gh auth token", "flowy gh extension install x",
                    "flowy gh repo delete", "flowy gh api -X POST repos/o/r/issues",
                    "~/git/flowy/bin/flowy gh pr create", "rtk flowy gh pr merge 1", "~/git/flowy/bin/flowy ws repo",
                    "~/git/flowy/bin/flowy-pr-post x", "~/git/flowy/bin/flowy-state x close", "rtk gh pr create"):
            with self.subTest(cmd=cmd):
                self.assertFalse(allowed(reviewer, self.q(cmd)), cmd)
        # no engine-wide or rtk-wide grant for the reviewer
        for rule in reviewer:
            self.assertNotIn(rule, ("Bash(rtk *)", f"Bash({self.fh}/bin/*)"))
            self.assertNotRegex(rule, r"gh (pr create|auth|extension|pr comment|pr merge|issue create)")


class AuditTest(unittest.TestCase):
    # the shared runner may spawn gh; the only other direct call sites are these known legacy ones, which still run
    # under the `token_env` credential until Task 3 lands on main (follow-up): (file, line fragment)
    RUNNER = "bin/flowy_github.py"
    DISPLAY_ONLY = (("bin/flowy-state", '" ".join(["gh", *(f\'"{a}"\''),)  # renders a planned action, runs nothing
    LEGACY_GH = (("bin/flowy-state", 'subprocess.run(["gh", "pr", "view", str(pr)'),
                 ("bin/flowy-state", 'subprocess.run(["gh", *argv]'),
                 ("tui/board_sync.py", 'run(["gh", "pr", "list"'))
    LIST_FORM = re.compile(r"""\[\s*["']gh["']\s*[,\]]|\(\s*["']gh["']\s*,\s*["'](pr|issue|repo|api)\b""")
    SHELL_FORM = re.compile(r"(?<!flowy )(?:(?:^|[;&|(\s])gh\s+(?:pr|issue|repo|api)\b|[\"']gh\s+(?:pr|issue|repo|api)\b)")  # non-.py only
    PERMISSION = re.compile(r"Bash\([^)]*\)")

    def _direct_sites(self):
        sites = []
        files = [p for d in ("bin", "tui") for p in (ROOT / d).rglob("*")
                 if p.is_file() and "__pycache__" not in p.parts and p.suffix in ("", ".py")]
        for p in files:
            rel = str(p.relative_to(ROOT))
            try:
                lines = p.read_text().splitlines() or [""]
            except UnicodeDecodeError:
                continue
            for n, line in enumerate(lines, 1):
                code = self.PERMISSION.sub("", line)  # permission strings are not invocations
                is_py = p.suffix == ".py" or "python" in lines[0]  # Python messages may mention `gh pr ...`
                shell = not is_py and not code.lstrip().startswith("#") and self.SHELL_FORM.search(code)
                if self.LIST_FORM.search(code) or shell:
                    sites.append((rel, n, line))
        return sites

    # 4
    def test_runtime_github_calls_use_shared_runner(self):
        offenders = [f"{rel}:{n}" for rel, n, line in self._direct_sites()
                     if rel != self.RUNNER
                     and not any(rel == f and frag in line for f, frag in self.LEGACY_GH + self.DISPLAY_ONLY)]
        self.assertEqual(offenders, [], "direct `gh` process invocation outside the shared runner")
        # every known legacy site still exists (drop the entry when it is migrated) and uses the shared token_env
        sites = self._direct_sites()
        for f, frag in self.LEGACY_GH:
            self.assertTrue(any(rel == f and frag in line for rel, _, line in sites), f"stale legacy entry {f}: {frag}")
            self.assertIn("token_env", text(f), f"{f} may run gh directly only with the shared token_env")
        self.assertIn("run_gh", text("bin/flowy_github.py"))
        for rel in ("bin/flowy-task-step", "bin/flowy-issues", "bin/flowy-pr-comments", "bin/flowy-pr-post"):
            self.assertIn("flowy_github", text(rel), rel)
        # executable workflow examples never use a raw GitHub command
        prompt_files = [p for d in ("skills", "agents", "trackers") for p in (ROOT / d).rglob("*.md")]
        raw = []
        for p in prompt_files:
            for n, line in enumerate(p.read_text().splitlines(), 1):
                if RAW_GH.search(line) and "flowy-task-step" not in line:
                    raw.append(f"{p.relative_to(ROOT)}:{n}")
        self.assertEqual(raw, [], "raw `gh` command in a workflow prompt; use ~/git/flowy/bin/flowy gh")
        for rel, expect in (("skills/flowy-feature/forms/state.md", "flowy gh pr checks"),
                            ("skills/flowy-feature/running.md", "flowy gh pr checks"),
                            ("skills/flowy-pr-fixer/SKILL.md", "flowy gh pr view"),
                            ("skills/flowy-templater/SKILL.md", "flowy gh --task-dir"),
                            ("agents/explorer.md", "flowy gh issue view"),
                            ("agents/plan-reviewer.md", "flowy gh pr view"),
                            ("agents/code-reviewer.md", "flowy gh pr view"),
                            ("agents/verifier.md", "flowy gh pr view"),
                            ("trackers/github.md", "flowy gh issue view")):
            self.assertIn(expect, text(rel), rel)

    # 5
    def test_workflow_auth_docs_reference_config(self):
        cfg = text("docs/config.md")
        m = re.search(r"^## GitHub[^\n]*\n(.*?)(?=^## |\Z)", cfg, re.S | re.M)
        self.assertIsNotNone(m, "docs/config.md needs a `## GitHub ...` section")
        sec = m.group(1).lower()
        for needle in ("token_cmd", "working directory", "flowy_ws", "task", "github.com", "host", "not set",
                       "error", "flowy gh"):
            self.assertIn(needle, sec, f"config GitHub section must cover {needle!r}")
        for rel in ("trackers/github.md", "skills/flowy-feature/SKILL.md", "skills/flowy-pr-fixer/SKILL.md",
                    "skills/flowy-templater/SKILL.md"):
            self.assertRegex(text(rel), r"docs/config\.md", f"{rel} must link to the credential docs")
        rel = text("docs/releasing.md")
        self.assertRegex(rel, r"(?is)gh release create.{0,400}maintainer|maintainer.{0,400}gh release create")
        self.assertRegex(rel, r"(?i)authenticat")
        for doc in ("docs/stages.md", "README.md", "cookbook/agterm/README.md"):
            t = text(doc)
            self.assertIn("flowy gh pr create", t, f"{doc} must document the migrated PR-create trigger")
            self.assertRegex(t, r"gh pr create", doc)
