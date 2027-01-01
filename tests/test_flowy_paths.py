"""bin/flowy_paths.py: portable paths in shared records (ADR 0077)."""
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN
from tests.state_helper import write_state

sys.path.insert(0, str(BIN))
import flowy_paths  # noqa: E402


class PathsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        h = str(self.home)
        self.h = h
        self.wt, self.repo = f"{h}/wt/x-1", f"{h}/git/x"
        self.features, self.flowy = f"{h}/git/flowy/workspaces/w/features", f"{h}/git/flowy"
        self.roots = flowy_paths.make_roots(worktree=self.wt, repo=self.repo, features=self.features,
                                            flowy=self.flowy, home=h)

    def cases(self):
        h = self.h
        return {
            f"{h}/wt/x-1/src/a.py": "$WORKTREE/src/a.py",
            f"{h}/git/x/b": "$REPO/b",
            f"{h}/git/flowy/workspaces/w/features/f/log.md": "$FEATURES/f/log.md",
            f"{h}/git/flowy/bin/x": "$FLOWY/bin/x",
            f"{h}/notes/y": "~/notes/y",
            f"{h}/git/flowy-ws/z": "~/git/flowy-ws/z",
            "/tmp/q": "/tmp/q",
            "/opt/r": "/opt/r",
            f"/x{h}/k": f"/x{h}/k",
            f"cd '{h}/git/x' && ls": "cd '$REPO' && ls",
            f"see {h}/git/x": "see $REPO",
            "$REPO/b": "$REPO/b",
        }

    def test_to_portable_roots_and_boundary(self):
        for text, expected in self.cases().items():
            with self.subTest(text):
                once = flowy_paths.to_portable(text, self.roots)
                self.assertEqual(once, expected)
                self.assertEqual(flowy_paths.to_portable(once, self.roots), once)
        with self.subTest("equal length: $REPO wins over $FLOWY"):
            roots = flowy_paths.make_roots(repo=self.flowy, flowy=self.flowy, home=self.h)
            self.assertEqual(flowy_paths.to_portable(f"{self.flowy}/a", roots), "$REPO/a")

    def test_from_portable_reverses_tokens(self):
        for text in self.cases():
            if "$REPO/b" == text:
                continue
            with self.subTest(text):
                ported = flowy_paths.to_portable(text, self.roots)
                self.assertEqual(flowy_paths.from_portable(ported, self.roots), text)
        with self.subTest("a token without a root stays"):
            roots = flowy_paths.make_roots(repo=self.repo, home=self.h)
            self.assertEqual(flowy_paths.from_portable("$WORKTREE/a", roots), "$WORKTREE/a")
        with self.subTest("a symlinked root also matches its real path"):
            real = self.tmp / "real"
            real.mkdir()
            link = self.tmp / "link"
            link.symlink_to(real)
            roots = flowy_paths.make_roots(repo=str(link), home=self.h)
            self.assertEqual(flowy_paths.to_portable(f"{real}/b", roots), "$REPO/b")
            self.assertEqual(flowy_paths.to_portable(f"{link}/b", roots), "$REPO/b")

    def test_port_state_fields(self):
        w, r, h = self.wt, self.repo, self.h
        fdir = pathlib.Path(self.features) / "f"
        state = {
            "branch": f"{h}/branch", "repo": r, "plan_approval": {"text": f"{w}/p"},
            "tasks": {
                "1": {"worktree": w, "note": f"cannot open {w}/a.py", "run": {"refused": f"no {w}/p"},
                      "flow": {"reason": f"r {r}/x", "last": {"reason": f"l {h}/n"},
                               "before": {"reason": f"b {w}/z"}}},
                "2": {"note": f"see {w}/q"},
            },
            "needs": [{"id": "n1", "task": "1", "text": f"open {w}/a", "options": [f"{w}/a"], "answer": f"{w}/a"},
                      {"id": "n2", "task": "2", "text": f"open {w}/a"}],
            "requests": [{"payload": {"task": "1", "text": f"{w}/t", "what": f"{r}/w", "title": f"{h}/ti"},
                          "refused": f"{w}/r", "closed": f"{r}/c", "reason": f"{h}/rr"}],
        }
        out = flowy_paths.port_state(state, fdir)
        t1 = out["tasks"]["1"]
        self.assertEqual(t1["note"], "cannot open $WORKTREE/a.py")
        self.assertEqual(t1["run"]["refused"], "no $WORKTREE/p")
        self.assertEqual(t1["flow"]["reason"], "r $REPO/x")
        self.assertEqual(t1["flow"]["last"]["reason"], "l ~/n")
        self.assertEqual(t1["flow"]["before"]["reason"], "b $WORKTREE/z")
        self.assertEqual(out["needs"][0]["text"], "open $WORKTREE/a")
        self.assertEqual(out["needs"][1]["text"], f"open ~/wt/x-1/a")
        self.assertEqual(out["tasks"]["2"]["note"], "see ~/wt/x-1/q")
        req = out["requests"][0]
        self.assertEqual((req["payload"]["text"], req["payload"]["what"], req["payload"]["title"]),
                         ("$WORKTREE/t", "$REPO/w", "~/ti"))
        self.assertEqual((req["refused"], req["closed"], req["reason"]), ("$WORKTREE/r", "$REPO/c", "~/rr"))
        with self.subTest("other fields are not ported"):
            self.assertEqual(out["branch"], f"{h}/branch")
            self.assertEqual(out["repo"], r)
            self.assertEqual(t1["worktree"], w)
            self.assertEqual(out["needs"][0]["options"], [f"{w}/a"])
            self.assertEqual(out["needs"][0]["answer"], f"{w}/a")
            self.assertEqual(out["plan_approval"], {"text": f"{w}/p"})

    def test_feature_roots(self):
        fdir = pathlib.Path(self.features) / "f"
        fdir.mkdir(parents=True)
        state = {"repo": self.repo, "tasks": {"1": {"worktree": self.wt}}}
        got = {(str(p), t) for p, t in flowy_paths.feature_roots(fdir, state, task="1")}
        for pair in ((self.wt, "$WORKTREE"), (self.repo, "$REPO"), (str(fdir.parent), "$FEATURES"),
                     (str(flowy_paths.ENGINE), "$FLOWY"), (self.h, "~")):
            self.assertIn(pair, got)
        with self.subTest("no state.json"):
            tokens = {t for _, t in flowy_paths.feature_roots(fdir)}
            self.assertNotIn("$WORKTREE", tokens)
            self.assertNotIn("$REPO", tokens)
            self.assertIn("$FEATURES", tokens)
        with self.subTest("broken state.json"):
            (fdir / "state.json").write_text("{")  # raw-state-ok
            tokens = {t for _, t in flowy_paths.feature_roots(fdir, task="1")}
            self.assertNotIn("$WORKTREE", tokens)
            self.assertIn("$FLOWY", tokens)
        with self.subTest("task_roots equals feature_roots of the task"):
            write_state(fdir, {"repo": self.repo, "tasks": {"1": {"stage": "todo", "worktree": self.wt}}})
            task_dir = fdir / "tasks" / "1"
            self.assertEqual(flowy_paths.task_roots(task_dir), flowy_paths.feature_roots(fdir, task="1"))
            self.assertIn((self.wt, "$WORKTREE"), [(str(p), t) for p, t in flowy_paths.task_roots(task_dir)])

    def test_home_paths_and_tilde(self):
        h = self.h
        users, linux = "/" + "Users", "/" + "home"
        text = "\n".join([f"see {h}/a.md", f"`{users}/bob/x/y.py`", f"log in {linux}/ann/w",
                          "~/ok and /tmp/ok and /opt/ok", f"/x/home/eve/k and {linux}/<user>"])
        self.assertEqual(flowy_paths.home_paths(text, home=h),
                         [(1, f"{h}/a.md"), (2, f"{users}/bob/x/y.py"), (3, f"{linux}/ann/w")])
        self.assertEqual(flowy_paths.home_to_tilde(text, home=h).split("\n"),
                         ["see ~/a.md", "`~/x/y.py`", "log in ~/w", "~/ok and /tmp/ok and /opt/ok",
                          f"/x/home/eve/k and {linux}/<user>"])

    def test_is_local(self):
        for rel in (".run/brief.md", "tasks/1/.run/x", "inbox/a.json", "outcome/o.json", "validate/logs/unit.log",
                    "visual/a.png", "cost/s.json", "state.local.json", ".state.lock", "x.tmp"):
            with self.subTest(rel):
                self.assertTrue(flowy_paths.is_local(rel))
        for rel in ("log.md", "cost.md", "validate/results/unit.json", "tasks/1/result.md", "state.json",
                    "events.jsonl"):
            with self.subTest(rel):
                self.assertFalse(flowy_paths.is_local(rel))
