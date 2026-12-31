import json
import pathlib
import subprocess
import tempfile
import unittest

from tests.helpers import git_repo, run, write
from tests.state_helper import write_state


def git(repo, *args):
    r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                        *args], cwd=repo, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def plan(n, rows):
    body = "\n".join(f"| `{p}` | {k} | x |" for p, k in rows)
    return (f"---\ntask: {n}\nbranch: b{n}\nbase: main\nreview: fast\n---\n## Goal\nx\n## Files\n"
            f"| File | New / changed | What |\n|---|---|---|\n{body}\n")


class BacktestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = git_repo()
        self.addCleanup(self.tmp.cleanup)
        self.repo = pathlib.Path(self.tmp.name)

    def merge(self, pr, files):
        base = git(self.repo, "rev-parse", "--abbrev-ref", "HEAD")
        git(self.repo, "checkout", "-q", "-b", f"b{pr}")
        for p in files:
            write(self.repo, p, f"pr {pr}\n")
        git(self.repo, "add", *files)
        git(self.repo, "commit", "-q", "-m", f"change {pr}")
        git(self.repo, "checkout", "-q", base)
        git(self.repo, "merge", "--no-ff", "-q", "-m", f"Merge pull request #{pr} from o/b{pr}", f"b{pr}")

    def test_backtest_classifies(self):
        write(self.repo, "docs/adr/README.md", "# index\n")
        git(self.repo, "add", "docs")
        git(self.repo, "commit", "-q", "-m", "init")
        self.merge(7, ["docs/adr/0001-a.md", "docs/adr/README.md"])
        self.merge(8, ["docs/adr/0002-b.md"])
        ws = self.repo / "ws"
        write(ws, "flowy.yaml", 'analyze:\n  rules:\n    - {when: "src/*.py", need: "docs/x.md"}\n')
        feat = ws / "features" / "f1"
        for n, rows in ((1, [("docs/adr/0001-a.md", "new")]), (2, [("docs/adr/0002-b.md", "new")]),
                        (3, [("src/a.py", "changed")])):
            write(feat, f"tasks/{n}/0_plan.md", plan(n, rows))
        state = {"tasks": {"1": {"pr": 7, "stage": "merged"}, "2": {"pr": 8, "stage": "merged"},
                           "3": {"stage": "merged"}}}
        write_state(feat, state)
        want = ["f1 task 1 adr-index docs/adr/README.md catch",
                "f1 task 2 adr-index docs/adr/README.md false-alarm",
                "f1 task 3 rules[0] docs/x.md unknown",
                "backtest: 3 plans, 1 catch, 1 false-alarm, 1 unknown"]
        with self.subTest("numeric pr"):
            rc, out = run("flowy-analyze", "--backtest", str(ws / "features"), cwd=self.repo)
            self.assertEqual(0, rc)
            self.assertEqual(want, out)
        with self.subTest("pr as URL"):
            state["tasks"]["1"]["pr"] = "https://github.com/o/r/pull/7"
            write_state(feat, state)
            rc, out = run("flowy-analyze", "--backtest", str(ws / "features"), cwd=self.repo)
            self.assertEqual(0, rc)
            self.assertEqual(want, out)

    def test_backtest_errors(self):
        with self.subTest("missing dir"):
            rc, out = run("flowy-analyze", "--backtest", str(self.repo / "nope"), cwd=self.repo)
            self.assertEqual(2, rc)
            self.assertEqual(1, len(out))
            self.assertTrue(out[0].startswith("backtest: "), out)
        with self.subTest("not a git repo"):
            with tempfile.TemporaryDirectory() as plain:
                (pathlib.Path(plain) / "features").mkdir()
                rc, out = run("flowy-analyze", "--backtest", str(pathlib.Path(plain) / "features"), cwd=plain)
            self.assertEqual(2, rc)
            self.assertEqual(1, len(out))
            self.assertTrue(out[0].startswith("backtest: "), out)


class BacktestDocTest(unittest.TestCase):
    ROOT = pathlib.Path(__file__).resolve().parent.parent

    def test_backtest_doc(self):
        doc = self.ROOT / "docs" / "analyze-backtest.md"
        self.assertTrue(doc.is_file(), "docs/analyze-backtest.md is missing")
        text = doc.read_text()
        self.assertIn("flowy-analyze --backtest", text)
        summary = [ln for ln in text.splitlines() if ln.startswith("backtest: ")]
        self.assertTrue(summary, "no summary line starting 'backtest: '")
        for word in ("plans,", "catch,", "false-alarm,", "unknown"):
            self.assertIn(word, summary[-1])

    def test_commit_guard_unchanged(self):
        base = "epic/event-driven-coordinator-5"
        guard = ["bin/flowy-task-step", "bin/flowy_scope.py"]

        def exists(ref):
            return subprocess.run(["git", "rev-parse", "--verify", "-q", ref], cwd=self.ROOT,
                                  capture_output=True).returncode == 0

        ref = next((c for c in (base, "origin/" + base) if exists(c)), None)
        if ref:
            r = subprocess.run(["git", "diff", "--name-only", ref, "HEAD"], cwd=self.ROOT,
                               capture_output=True, text=True)
            self.assertEqual(0, r.returncode, r.stderr)
            # bin/flowy-task-step is intentionally changed by feature 546
            # (uses_feature_branch), so only the scope helper is diff-guarded.
            names = [n for n in r.stdout.split() if n != "bin/flowy-task-step"]
        else:
            # No base ref (CI checkout): the guard files must not be named by this
            # feature's commits.
            r = subprocess.run(["git", "log", "--format=%s", "-n", "200", "--", *guard],
                               cwd=self.ROOT, capture_output=True, text=True)
            names = [g for g in guard
                     if any("analyze-missing-rows" in s or "450 |" in s
                            for s in r.stdout.splitlines())]
        for g in guard:
            self.assertNotIn(g, names)


if __name__ == "__main__":
    unittest.main()
