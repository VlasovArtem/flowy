"""bin/flowy-state: link subcommand, task issue/pr validation, github_repo resolution (subprocess tests)."""
import json
import os
import pathlib
import stat
import subprocess
import tempfile
import unittest

from tests.helpers import BIN

SCRIPT = str(BIN / "flowy-state")

MD = """# State: demo

Phase: running

| Task | Phase | Branch | PR | Validation | Review | Cost |
|---|---|---|---|---|---|---|
| 1 | planned | - | - | - | - | - |
"""

FAKE_FLOWY = """#!/bin/sh
echo "$FLOWY_WS $*" >> "$FAKE_LOG"
[ -n "$FAKE_OUT" ] && echo "$FAKE_OUT"
exit "${FAKE_RC:-0}"
"""


class StateLinksTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name).resolve()
        self.ws = self.root / "myws"
        self.dir = self.ws / "features" / "feat"
        self.dir.mkdir(parents=True)
        (self.ws / "flowy.yaml").write_text("name: myws\n")
        self.bindir = self.root / "fakebin"
        self.bindir.mkdir()
        fake = self.bindir / "flowy"
        fake.write_text(FAKE_FLOWY)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        self.log = self.root / "fake.log"

    def st(self, *args, fdir=None, out="", rc=0):
        e = dict(os.environ)
        e["PATH"] = f"{self.bindir}{os.pathsep}{e['PATH']}"
        e["FAKE_LOG"] = str(self.log)
        e["FAKE_OUT"] = out
        e["FAKE_RC"] = str(rc)
        e.pop("FLOWY_WS", None)
        return subprocess.run([SCRIPT, str(fdir or self.dir), *args], capture_output=True, text=True, env=e, timeout=20)

    def state(self, fdir=None):
        return json.loads(((fdir or self.dir) / "state.json").read_text())

    def raw(self, fdir=None):
        return ((fdir or self.dir) / "state.json").read_text()

    def init(self, **kw):
        (self.dir / "state.md").write_text(MD)
        r = self.st("init", "--title", "Demo", **kw)
        self.assertEqual(r.returncode, 0, r.stderr)

    def row_pr(self):
        rows = [l for l in (self.dir / "state.md").read_text().splitlines() if l.startswith("| 1 |")]
        return [c.strip() for c in rows[0].strip("|").split("|")][3]

    def test_link_issue_and_force(self):
        self.init()
        r = self.st("link", "issue=54")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["issue"], 54)
        r = self.st("link", "issue=99")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.state()["issue"], 54)
        r = self.st("link", "issue=99", "--force")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["issue"], 99)

    def test_task_issue_and_pr_normalization(self):
        self.init()
        self.assertEqual(self.st("link", "repo=VlasovArtem/flowy").returncode, 0)
        r = self.st("task", "1", "issue=55")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["tasks"]["1"]["issue"], 55)
        r = self.st("task", "1", "pr=https://github.com/VlasovArtem/flowy/pull/77")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["tasks"]["1"]["pr"], 77)
        self.assertEqual(self.row_pr(), "77")
        r = self.st("task", "1", "pr=", "issue=")
        self.assertEqual(r.returncode, 0, r.stderr)
        t = self.state()["tasks"]["1"]
        self.assertIn(t.get("pr"), ("", None))
        self.assertIn(t.get("issue"), ("", None))
        self.assertEqual(self.row_pr(), "-")
        before = self.raw()
        r = self.st("task", "1", "pr=https://github.com/other/repo/pull/77")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.raw(), before)
        r = self.st("task", "9", "pr=88")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["tasks"]["9"]["pr"], 88)

    def test_github_repo_resolution(self):
        r = self.st("init", "--title", "Demo", out="VlasovArtem/flowy")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state().get("github_repo"), "VlasovArtem/flowy")
        self.assertIn("myws ws github.repo", self.log.read_text())
        # link fills it as well when unset
        d2 = self.ws / "features" / "feat2"
        d2.mkdir()
        self.assertEqual(self.st("init", "--title", "D2", fdir=d2).returncode, 0)
        self.assertNotIn("github_repo", self.state(d2))
        r = self.st("link", "issue=1", fdir=d2, out="VlasovArtem/flowy")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state(d2)["github_repo"], "VlasovArtem/flowy")
        # outside a workspace: flowy ws is not called, github_repo stays unset
        outside = self.root / "plain"
        outside.mkdir()
        self.log.unlink()
        r = self.st("init", "--title", "O", fdir=outside, out="VlasovArtem/flowy")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.st("link", "issue=3", fdir=outside, out="VlasovArtem/flowy")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("github_repo", self.state(outside))
        self.assertFalse(self.log.exists())

    def test_pr_issues_field(self):
        self.init()
        r = self.st("feature", "pr_issues=10,11,12")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["pr_issues"], "10,11,12")
        before = self.raw()
        for value in ("10, 11", "abc", "#10"):
            with self.subTest(value=value):
                self.assertNotEqual(self.st("feature", f"pr_issues={value}").returncode, 0)
                self.assertEqual(self.raw(), before)
        r = self.st("feature", "pr_issues=")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.state().get("pr_issues"))

    def test_changing_pr_drops_pr_issues(self):
        self.init()
        self.assertEqual(self.st("link", "repo=o/r").returncode, 0)
        steps = ((("pr=7", "pr_issues=10,11"), "10,11"),
                 (("pr=7",), "10,11"),          # unchanged
                 (("pr=8",), None),             # a new PR
                 (("pr=9", "pr_issues=12"), "12"))  # given in the same call
        for args, expected in steps:
            with self.subTest(args=args):
                r = self.st("feature", *args)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.state().get("pr_issues"), expected)

    def test_invalid_issue_and_pr_rejected(self):
        self.init()
        self.assertEqual(self.st("task", "1", "note=x").returncode, 0)
        before = self.raw()
        cases = [("link", "issue=0"), ("link", "issue=-5"), ("link", "issue=abc"),
                 ("task", "1", "issue=0"), ("task", "1", "issue=-5"), ("task", "1", "issue=abc"),
                 ("task", "1", "pr=0"), ("task", "1", "pr=-1"), ("task", "1", "pr=abc"),
                 ("task", "1", "pr=https://example.com/foo")]
        for args in cases:
            with self.subTest(args=args):
                r = self.st(*args)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("flowy-state:", r.stderr)
                self.assertEqual(self.raw(), before)

    def test_link_idempotent_and_repo_preserved(self):
        self.init()
        self.assertEqual(self.st("link", "issue=54").returncode, 0)
        r = self.st("link", "issue=54")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["issue"], 54)
        self.assertEqual(self.st("link", "repo=owner/a").returncode, 0)
        self.assertEqual(self.state()["github_repo"], "owner/a")
        self.assertEqual(self.st("init", "--title", "Demo", out="owner/b").returncode, 0)
        self.assertEqual(self.state()["github_repo"], "owner/a")
        self.assertEqual(self.st("link", "issue=54", out="owner/b").returncode, 0)
        self.assertEqual(self.state()["github_repo"], "owner/a")
        r = self.st("link", "repo=owner/b")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.state()["github_repo"], "owner/a")
        r = self.st("link", "repo=owner/b", "--force")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["github_repo"], "owner/b")

    def test_github_repo_failure_and_bad_repo(self):
        r = self.st("init", "--title", "Demo", rc=2)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("github_repo", self.state())
        r = self.st("link", "issue=5", rc=2)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("github_repo", self.state())
        r = self.st("link", "issue=5", out="not a repo")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("github_repo", self.state())
        before = self.raw()
        for bad in (("link",), ("link", "--force"), ("link", "repo=bad repo!"),
                    ("link", "repo=owner/repo\n"), ("task", "1", "issue")):
            with self.subTest(bad=bad):
                r = self.st(*bad)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(self.raw(), before)

    def test_feature_sets_branch_and_pr(self):
        self.init()
        r = self.st("feature", "branch=epic/feat", "pr=12")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.state().get("branch"), self.state().get("pr")), ("epic/feat", 12))
        self.assertEqual(self.st("link", "repo=VlasovArtem/flowy").returncode, 0)
        r = self.st("feature", "pr=https://github.com/VlasovArtem/flowy/pull/13")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.state().get("branch"), self.state().get("pr")), ("epic/feat", 13))
        r = self.st("feature", "branch=", "pr=")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("branch", self.state())
        self.assertNotIn("pr", self.state())
        self.assertEqual(self.row_pr(), "-")

    def test_feature_accepts_any_git_branch_name(self):
        self.init()
        r = self.st("feature", "branch=epic/feat#1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state().get("branch"), "epic/feat#1")

    def test_feature_rejects_bad_input(self):
        self.init()
        r = self.st("feature", "pr=12")
        self.assertEqual(r.returncode, 0, r.stderr)
        before = self.raw()
        for args in (("color=red",), ("branch=a..b",), ("pr=x",), (), ("branch=epic/a", "pr=0")):
            with self.subTest(args=args):
                r = self.st("feature", *args)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("flowy-state:", r.stderr)
                self.assertEqual(self.raw(), before)


if __name__ == "__main__":
    unittest.main()
