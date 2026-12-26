import importlib.util
import json
import pathlib
import unittest
from importlib.machinery import SourceFileLoader

from tests.helpers import BIN, git_repo, run, write
from tests.test_flowy_analyze import PLAN, SPECS, TASK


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
            write(feat, "state.json", json.dumps({"tasks": {"1": {"stage": stage}}}))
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


if __name__ == "__main__":
    unittest.main()
