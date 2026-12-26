"""`flowy-red-replay`: saved RED logs through the old and the new check (AC-37)."""
import importlib.machinery
import importlib.util
import json
import pathlib
import subprocess
import tempfile
import unittest

from tests.helpers import BIN

PKG = "example.com/m/p"
SCRIPT = BIN / "flowy-red-replay"


def load():
    loader = importlib.machinery.SourceFileLoader("flowy_red_replay", str(SCRIPT))
    spec = importlib.util.spec_from_loader("flowy_red_replay", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def ev(action, test=None, **extra):
    e = {"Action": action, "Package": PKG}
    if test:
        e["Test"] = test
    e.update(extra)
    return json.dumps(e)


def failing(test):
    return "\n".join([ev("run", test), ev("fail", test), ev("fail")]) + "\n"


def passing(test):
    return "\n".join([ev("run", test), ev("pass", test), ev("pass")]) + "\n"


def plan(rows):
    head = "---\ntask: 1\nfeature: f\n---\n\n# Task 1\n\n## Tests first\n"
    head += "| # | AC | Test | Kind | Scenario | Expected |\n|---|---|---|---|---|---|\n"
    body = "".join(f"| {i} | AC-1 | {name} | {kind} | s | e |\n" for i, (name, kind) in enumerate(rows, 1))
    return head + body


class ReplayTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="flowy replay ")
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        self.features = self.root / "features"

    def task(self, feature, n, rows, logs):
        d = self.features / feature / "tasks" / str(n)
        (d / "validate" / "logs").mkdir(parents=True)
        (d / "0_plan.md").write_text(plan(rows), encoding="utf-8")
        for name, text in logs.items():
            (d / "validate" / "logs" / name).write_text(text, encoding="utf-8")
        return d

    def test_old_and_new_counts(self):
        d = self.task(
            "f", 1, [("p.TestA", "unit"), ("p.TestB", "integration")],
            {"red-unit-100000-1.log": failing("TestA") + failing("TestB")},
        )
        res = load().replay_task(d)
        self.assertEqual(res["old"], {"regress": 1})
        self.assertEqual(res["new"], {"ok": 1})
        self.assertEqual(res["logs"], 1)

    def test_exit_code_rule_and_absent(self):
        mod = load()
        with self.subTest("passing log: exit taken as 0"):
            d = self.task("f1", 1, [("p.TestA", "unit")], {"red-unit-100000-1.log": passing("TestA")})
            res = mod.replay_task(d)
            self.assertEqual(res["old"], {"passes": 1})
            self.assertEqual(res["new"], {"passes": 1})
        with self.subTest("failing log: exit taken as non-zero"):
            d = self.task("f2", 1, [("p.TestA", "unit")], {"red-unit-100000-1.log": failing("TestA")})
            res = mod.replay_task(d)
            self.assertEqual(res["old"], {"ok": 1})
            self.assertEqual(res["new"], {"ok": 1})
        with self.subTest("planned row in no log is absent"):
            d = self.task(
                "f3", 1, [("p.TestA", "unit"), ("p.TestC", "unit")],
                {"red-unit-100000-1.log": failing("TestA")},
            )
            res = mod.replay_task(d)
            self.assertEqual(res["absent"], 1)
            self.assertEqual(res["old"].get("absent"), 1)
            self.assertEqual(res["new"].get("absent"), 1)

    def test_cli_over_features(self):
        self.task("f1", 1, [("p.TestA", "unit"), ("p.TestB", "integration")],
                  {"red-unit-100000-1.log": failing("TestA") + failing("TestB")})
        self.task("f2", 1, [("p.TestA", "unit")], {"red-unit-100000-1.log": passing("TestA")})
        base = [str(SCRIPT), "--features", str(self.features)]
        text = subprocess.run(base, capture_output=True, text=True)
        self.assertEqual(text.returncode, 0, text.stderr)
        for word in ("reason", "old", "new", "logs"):
            self.assertIn(word, text.stdout)
        out = subprocess.run(base + ["--json"], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        data = json.loads(out.stdout)
        for key in ("old", "new", "absent", "logs"):
            self.assertIn(key, data)
        self.assertEqual(data["logs"], 2)
        self.assertEqual(data["old"], {"regress": 1, "passes": 1})
        self.assertEqual(data["new"], {"ok": 1, "passes": 1})


if __name__ == "__main__":
    unittest.main()
