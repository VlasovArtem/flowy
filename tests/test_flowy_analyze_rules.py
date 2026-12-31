import importlib.util
import json
import pathlib
import sys
import unittest
from importlib.machinery import SourceFileLoader

from tests.helpers import BIN, git_repo, run, write
from tests.test_flowy_analyze import PLAN, SPECS, TASK
from tests.state_helper import write_state

sys.path.insert(0, str(BIN))
import flowy_scope  # noqa: E402


def load_analyze():
    loader = SourceFileLoader("flowy_analyze_rules", str(BIN / "flowy-analyze"))
    spec = importlib.util.spec_from_loader("flowy_analyze_rules", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


RULE = {"when": "cookbook/*/*.md", "kind": "new", "need": "{dir}/README.md", "why": "w"}


def rule(**kw):
    return {"id": "rules[0]", "level": "warn", "kind": "any", **{**RULE, **kw}}


class AnalyzeRulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_analyze()

    def test_rule_findings(self):
        f = self.mod.rule_findings
        with self.subTest("a: missing need"):
            self.assertEqual(
                [("rules[0]", "cookbook/agterm/README.md", "warn",
                  "cookbook/agterm/x.md needs cookbook/agterm/README.md in Files (w)")],
                f({"cookbook/agterm/x.md": "new"}, [rule()]))
        with self.subTest("b: need present"):
            self.assertEqual([], f({"cookbook/agterm/x.md": "new", "cookbook/agterm/README.md": "changed"},
                                   [rule()]))
        with self.subTest("c: row equals its own need"):
            self.assertEqual([], f({"cookbook/agterm/README.md": "new"}, [rule()]))
        with self.subTest("d: kind mismatch"):
            self.assertEqual([], f({"cookbook/agterm/x.md": "changed"}, [rule()]))
        with self.subTest("e: default kind any, level fail"):
            out = f({"cookbook/agterm/x.md": "changed"}, [rule(kind="any", level="fail")])
            self.assertEqual(1, len(out))
            self.assertEqual("fail", out[0][2])
        with self.subTest("f: one finding per need"):
            out = f({"cookbook/agterm/x.md": "new", "cookbook/agterm/y.md": "new"}, [rule()])
            self.assertEqual(1, len(out))
            self.assertEqual("cookbook/agterm/x.md needs cookbook/agterm/README.md in Files (w)", out[0][3])
        with self.subTest("g: name placeholder"):
            out = f({"src/a.py": "changed"},
                    [rule(when="src/*.py", kind="any", need="tests/test_{name}", why="")])
            self.assertEqual(1, len(out))
            self.assertEqual("tests/test_a.py", out[0][1])
            self.assertEqual("src/a.py needs tests/test_a.py in Files", out[0][3])

    def make_ws(self, yaml_text, stage=None):
        tmp = git_repo()
        self.addCleanup(tmp.cleanup)
        repo = pathlib.Path(tmp.name)
        write(repo, "src/a.py", "")
        ws = repo / "ws"
        write(ws, "flowy.yaml", yaml_text)
        feat = ws / "features" / "feat"
        write(feat, "0_specs.md", SPECS)
        write(feat, "1_plan.md", PLAN)
        task = TASK.replace("| `src/a.py` | changed | x |",
                            "| `src/a.py` | changed | x |\n| `cookbook/g/x.md` | new | x |\n| `docs/y.md` | new | x |")
        write(feat, "tasks/1/0_plan.md", task)
        if stage:
            write_state(feat, {"tasks": {"1": {"stage": stage}}})
        return repo, feat

    def test_rules_in_analyze_output(self):
        warn_rule = '{when: "cookbook/*/*.md", kind: new, need: "{dir}/README.md", why: "listed"}'
        fail_rule = '{when: "docs/*.md", need: "docs/index.md", level: fail, why: "index"}'
        both = f"analyze:\n  rules:\n    - {warn_rule}\n    - {fail_rule}\n"
        repo, feat = self.make_ws(both)
        rc, out = run("flowy-analyze", str(feat), cwd=repo)
        self.assertEqual(1, rc, out)
        self.assertIn("WARN task 1: cookbook/g/x.md needs cookbook/g/README.md in Files (listed)", out)
        self.assertIn("FAIL task 1: docs/y.md needs docs/index.md in Files (index)", out)
        repo, feat = self.make_ws(f"analyze:\n  rules:\n    - {warn_rule}\n")
        rc, out = run("flowy-analyze", str(feat), cwd=repo)
        self.assertEqual(0, rc, out)
        self.assertIn("WARN task 1: cookbook/g/x.md needs cookbook/g/README.md in Files (listed)", out)
        self.assertEqual("PASS analyze: 2 ACs, 1 tasks, 0 fail, 2 warn", out[-1])
        repo, feat = self.make_ws(both, stage="merged")
        rc, out = run("flowy-analyze", str(feat), cwd=repo)
        self.assertEqual(0, rc, out)
        self.assertFalse([l for l in out if " needs " in l], out)

    def test_visual_rules_follow_the_workspace_design(self):
        design = ("design:\n  reference: {html: ref.html}\n  size: 100x100\n  paths: [\"src/**\"]\n"
                  "  screens:\n    work: {reference: {select: '#w'}, app: {html: app.html, select: '#w'}, max_score: 0.05}\n")
        repo, feat = self.make_ws(design)
        write(feat, "0_specs.md", "# Specs\n## Acceptance criteria\n- **AC-1** a\n"
              "- **AC-2** The work screen is close: screen work: diff ≤ 0.05\n## Scope\n")
        plan = "## Tasks\n| # | Task | Depends on | Base | Review | Branch |\n|---|---|---|---|---|---|\n" \
               "| 1 | one | - | main | fast | b1 |\n\n## AC coverage\n| AC | Task | Tests |\n|---|---|---|\n" \
               "| AC-1 | 1 | T |\n| AC-2 | 1 | screen |\n"
        write(feat, "1_plan.md", plan)
        task = ("---\ntask: 1\nbranch: b1\nbase: main\nreview: fast\nscreens: work\n---\n## Goal\n"
                "x; ACs covered: AC-1, AC-2\n## Files\n| File | New / changed | What |\n|---|---|---|\n"
                "| `src/a.py` | changed | x |\n## Tests first\n"
                "| # | AC | Test | Kind | Scenario | Expected | Action | Cost |\n|---|---|---|---|---|---|---|---|\n"
                "| 1 | AC-1 | tests.test_a.T.test_one | unit | s | e | new: x | unit |\n")
        write(feat, "tasks/1/0_plan.md", task)
        rc, out = run("flowy-analyze", str(feat), cwd=repo)
        self.assertEqual(0, rc, out)
        write(feat, "tasks/1/0_plan.md", task.replace("screens: work\n", ""))
        rc, out = run("flowy-analyze", str(feat), cwd=repo)
        self.assertEqual(1, rc, out)
        self.assertTrue([l for l in out if l.startswith("FAIL") and "design.paths" in l], out)
        self.assertTrue([l for l in out if l.startswith("FAIL") and "'work'" in l and "no task" in l], out)
        write(feat.parent.parent, "flowy.yaml", "other: 1\n")
        rc, out = run("flowy-analyze", str(feat), cwd=repo)
        self.assertIn("FAIL task 1: AC-2 has no row in 'Tests first'", out)
        self.assertFalse([l for l in out if "screens" in l], out)

    def rules_of(self, text):
        tmp = git_repo()
        self.addCleanup(tmp.cleanup)
        return self.mod.load_rules(write(tmp.name, "flowy.yaml", text))

    def test_load_rules_errors(self):
        good = '- {when: "a/*", need: "b"}\n'
        cases = [
            ("a string", "analyze:\n  rules:\n    - nope\n", "analyze.rules[0]: not a mapping"),
            ("when missing", "analyze:\n  rules:\n    - {need: b}\n", "analyze.rules[0]: when must be a string"),
            ("need int", "analyze:\n  rules:\n    - {when: a, need: 3}\n", "analyze.rules[0]: need must be a string"),
            ("kind", "analyze:\n  rules:\n    - {when: a, need: b, kind: moved}\n",
             "analyze.rules[0]: kind must be one of new, changed, deleted, any"),
            ("level", "analyze:\n  rules:\n    - {when: a, need: b, level: error}\n",
             "analyze.rules[0]: level must be warn or fail"),
            ("placeholder", 'analyze:\n  rules:\n    - {when: a, need: "{stem}/x"}\n',
             "analyze.rules[0]: unknown placeholder {stem} in need"),
        ]
        for label, text, expected in cases:
            with self.subTest(label):
                rules, errors = self.rules_of(text)
                self.assertEqual([expected], errors)
                self.assertEqual([], rules)
        for label, text in (("list", "analyze: [1]\n"), ("rules mapping", "analyze: {rules: {}}\n")):
            with self.subTest(label):
                self.assertEqual(([], ["analyze.rules: must be a list"]), self.rules_of(text))
        with self.subTest("bad yaml"):
            rules, errors = self.rules_of("analyze: [\n")
            self.assertEqual([], rules)
            self.assertEqual(1, len(errors))
            self.assertTrue(errors[0].startswith("flowy.yaml: "), errors)
        with self.subTest("good rule after bad one"):
            rules, errors = self.rules_of("analyze:\n  rules:\n    - nope\n    " + good)
            self.assertEqual(["analyze.rules[0]: not a mapping"], errors)
            self.assertEqual(1, len(rules))
            self.assertEqual({"id": "rules[1]", "when": "a/*", "kind": "any", "need": "b",
                              "level": "warn", "why": ""}, rules[0])

    def test_no_workspace_no_rules(self):
        tmp = git_repo()
        self.addCleanup(tmp.cleanup)
        base = pathlib.Path(tmp.name)
        self.assertIsNone(self.mod.workspace_yaml(base / "x" / "feat"))
        write(base, "ws/flowy.yaml", "analyze: {}\n")
        self.assertEqual(base / "ws" / "flowy.yaml", self.mod.workspace_yaml(base / "ws" / "features" / "f"))
        self.assertIsNone(self.mod.workspace_yaml(base / "nows" / "features" / "f"))
        self.assertEqual(([], []), self.mod.load_rules(base / "missing.yaml"))
        self.assertEqual(([], []), self.mod.load_rules(None))
        self.assertEqual(([], []), self.rules_of("other: 1\n"))
        self.assertEqual(([], []), self.rules_of("analyze: {rules: []}\n"))

    def test_frozen_coordinator_config_without_visual(self):
        design = {"reference": {"html": "d.html"}}
        config = {"timeout": 3600, "max_actions": 44, "checks": ["unit"], "reviewers": ["reviewer"]}
        frozen = {"engine": "coordinator", "coordinator": {"config": config}}
        rebuilt = {"engine": "coordinator", "coordinator": {"config": dict(config, visual=True)}}
        cases = (  # name, front matter, feature state, design, expects a finding
            ("frozen config", {"screens": "work"}, frozen, design, True),
            ("config with visual", {"screens": "work"}, rebuilt, design, False),
            ("visual false", {"screens": "work"},
             {"engine": "coordinator", "coordinator": {"config": dict(config, visual=False)}}, design, True),
            ("screens none", {"screens": "none"}, frozen, design, False),
            ("no screens", {}, frozen, design, False),
            ("no design", {"screens": "work"}, frozen, None, False),
            ("design without reference", {"screens": "work"}, frozen, {"screens": {}}, False),
            ("engine tick", {"screens": "work"}, {"engine": "tick"}, design, False),
            ("coordinator without a config", {"screens": "work"}, {"engine": "coordinator", "coordinator": {}},
             design, False),
        )
        for name, front, state, section, expected in cases:
            with self.subTest(name):
                got = self.mod.visual_config_finding(4, front, state, section)
                if expected:
                    self.assertIsInstance(got, str)
                    for word in ("task 4", "visual", "flowy-state", "init"):
                        self.assertIn(word, got)
                else:
                    self.assertIsNone(got)


class VisualRulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_analyze()

    SECTION = {"paths": ["ui/**"], "max_score": "unset",
               "screens": {"work": {"max_score": 0.05}, "home": {}}}

    @staticmethod
    def acs(check):
        return flowy_scope.ac_texts(
            f"# Specs\n## Acceptance criteria\n- **AC-1** The screen is close\n  enough: {check}\n## Scope\n- In: x\n")

    def findings(self, check, tasks):
        return self.mod.visual_findings(self.acs(check), tasks, self.SECTION)

    @staticmethod
    def task(screens=None, paths=("ui/a/b.py",), open_=True):
        fm = {} if screens is None else {"screens": screens}
        return {"fm": fm, "paths": list(paths), "open": open_}

    def test_check_token_is_complete(self):
        self.assertEqual([], flowy_scope.visual_checks("screen work: diff ≤ 0.05x"))
        self.assertEqual([("work", 0.001)], flowy_scope.visual_checks("screen work: diff ≤ 1e-3"))
        self.assertEqual([], flowy_scope.visual_checks("screen work: diff ≤ 5%"))
        self.assertEqual([("work", 0.05)], flowy_scope.visual_checks("screen work: diff ≤ 0.05."))

    def test_visual_findings(self):
        work = {1: self.task("work", paths=("x.py",))}
        with self.subTest("unknown screen"):
            out = self.findings("screen x: diff ≤ 0.05", work)
            self.assertEqual(1, len(out), out)
            self.assertIn("AC-1", out[0])
            self.assertIn("'x'", out[0])
        with self.subTest("screen in no task"):
            out = self.findings("screen work: diff ≤ 0.05", {1: self.task("none", paths=("x.py",))})
            self.assertEqual(1, len(out), out)
            self.assertIn("AC-1", out[0])
            self.assertIn("'work'", out[0])
        with self.subTest("score under max_score"):
            out = self.findings("screen work: diff ≤ 0.02", work)
            self.assertEqual(1, len(out), out)
            self.assertIn("AC-1", out[0])
            self.assertIn("0.02", out[0])
            self.assertIn("0.05", out[0])
        with self.subTest("screen without max_score"):
            out = self.findings("screen home: diff ≤ 0.05", {1: self.task("home", paths=("x.py",))})
            self.assertEqual(1, len(out), out)
            self.assertIn("AC-1", out[0])
            self.assertIn("'home'", out[0])
        for score in ("0.05", "0.1"):
            with self.subTest("fine", score=score):
                self.assertEqual([], self.findings(f"screen work: diff ≤ {score}", work))
        with self.subTest("paths without screens"):
            out = self.findings("screen work: diff ≤ 0.05", {**work, 2: self.task()})
            self.assertEqual(1, len(out), out)
            self.assertIn("task 2", out[0])
            self.assertIn("ui/a/b.py", out[0])
        with self.subTest("screens none opts out"):
            self.assertEqual([], self.findings("screen work: diff ≤ 0.05", {**work, 2: self.task("none")}))
        for shape in ([], ""):
            with self.subTest("empty screens", screens=shape):
                out = self.findings("screen work: diff ≤ 0.05", {**work, 2: self.task(shape)})
                self.assertEqual(1, len(out), out)
                self.assertIn("task 2", out[0])
        with self.subTest("closed task"):
            self.assertEqual([], self.findings("screen work: diff ≤ 0.05",
                                               {**work, 2: self.task(open_=False)}))


class AnalyzeGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_analyze()

    @staticmethod
    def guard(**kw):
        return {"file": "tests/test_g.py", "line": 7, "forbid": "flowy_flow", "in": ["bin/*"],
                "except": ["bin/flowy_flow.py"], "level": "warn", **kw}

    def test_guard_findings(self):
        f = self.mod.guard_findings
        plan = "- bin/flowy-x imports flowy_flow to run it\n- other line\n"
        rows = {"bin/flowy-x": "new"}
        with self.subTest("match"):
            out = f(rows, plan, [self.guard()])
            self.assertEqual(1, len(out), out)
            self.assertEqual("warn", out[0][0])
            for part in ("bin/flowy-x", "flowy_flow", "tests/test_g.py"):
                self.assertIn(part, out[0][1])
        with self.subTest("basename mention"):
            self.assertEqual(1, len(f(rows, "- flowy-x uses flowy_flow\n", [self.guard()])))
        with self.subTest("level fail"):
            out = f(rows, plan, [self.guard(level="fail")])
            self.assertEqual(["fail"], [lvl for lvl, _ in out])
        with self.subTest("excepted"):
            self.assertEqual([], f({"bin/flowy_flow.py": "changed"}, "- bin/flowy_flow.py has flowy_flow\n",
                                   [self.guard()]))
        with self.subTest("glob mismatch"):
            self.assertEqual([], f(rows, plan, [self.guard(**{"in": ["tui/*"]})]))
        with self.subTest("deleted"):
            self.assertEqual([], f({"bin/flowy-x": "deleted"}, plan, [self.guard()]))
        with self.subTest("literal on another line"):
            self.assertEqual([], f(rows, "- bin/flowy-x is new\n- flowy_flow elsewhere\n", [self.guard()]))

    def test_parse_guards(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            (root / "tests").mkdir()
            (root / "tests" / "test_a.py").write_text(
                "# flowy-guard: forbid=foo in=bin/*,lib/* except=bin/ok level=fail\n"
                "# flowy-guard: in=bin/*\n"
                "# flowy-guard: forbid=x in=bin/* bogus=1\n"
                "# just a comment\n")
            guards, errors = self.mod.parse_guards(root)
        self.assertEqual(1, len(guards), guards)
        g = guards[0]
        self.assertEqual(("tests/test_a.py", 1, "foo", ["bin/*", "lib/*"], ["bin/ok"], "fail"),
                         (g["file"], g["line"], g["forbid"], g["in"], g["except"], g["level"]))
        self.assertEqual(2, len(errors), errors)
        self.assertTrue(errors[0].startswith("tests/test_a.py:2:"), errors)
        self.assertTrue(errors[1].startswith("tests/test_a.py:3:"), errors)

    def test_repo_guard_markers(self):
        guards, errors = self.mod.parse_guards(BIN.parent)
        self.assertEqual([], errors)
        self.assertTrue({"flowy_flow", "flowy-action", "flowy_actions"} <= {g["forbid"] for g in guards}, guards)


if __name__ == "__main__":
    unittest.main()
