"""Team-leader kit (docs/leader.md): the watcher's report rules and the start script's briefs, with no process."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import sys
import time
import unittest
from datetime import datetime, timedelta
from unittest import mock

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_leader  # noqa: E402


def load(name, file):
    loader = importlib.machinery.SourceFileLoader(name, str(BIN / file))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


watch = load("flowy_leader_watch", "flowy-leader-watch.py")
start = load("flowy_leader_start", "flowy-leader-start.py")


def pr(number=7, base="main", draft=False, mergeable="MERGEABLE", *conclusions):
    return {"number": number, "title": "t", "baseRefName": base, "headRefOid": "abcdef012", "isDraft": draft,
            "mergeable": mergeable, "statusCheckRollup": [{"name": "ci", "conclusion": c} for c in conclusions]}


def node(sid, name, status=None):
    return {"id": sid, "name": name, "status": status, "realized": True}


class WatcherTest(unittest.TestCase):
    def setUp(self):
        self.lines, self.views = [], {}
        self.watcher = watch.Watcher("m3", "main", {}, lambda *a: self.views.get(a[3]), self.lines.append)

    def prs(self, *items):
        self.watcher.prs(json.dumps(list(items)))
        out, self.lines[:] = list(self.lines), []
        return out

    def test_pr_reports_only_actionable_changes(self):
        self.assertEqual(self.prs(pr(7, "main", False, "MERGEABLE", "")), [])
        green = pr(7, "main", False, "MERGEABLE", "SUCCESS")
        self.assertEqual(self.prs(green), ["PR #7 (main) t: green abcdef0"])
        self.assertEqual(self.prs(green), [])
        self.assertIn("RED ci", self.prs(pr(7, "main", False, "MERGEABLE", "FAILURE"))[0])
        self.assertIn("CONFLICT", self.prs(pr(7, "main", False, "CONFLICTING", "SUCCESS"))[0])

    def test_green_draft_or_epic_task_pr_is_quiet(self):
        self.assertEqual(self.prs(pr(1, "main", True, "MERGEABLE", "SUCCESS"),
                                  pr(2, "epic/x", False, "MERGEABLE", "SUCCESS")), [])

    def test_merged_pr_reported_once_and_open_or_failed_view_is_not(self):
        self.prs(pr(7))
        self.assertEqual(self.prs(), [])  # gh pr view failed
        self.views["7"] = "OPEN into main"
        self.assertEqual(self.prs(), [])
        self.views["7"] = "MERGED into main\n"
        self.assertEqual(self.prs(), ["PR #7: MERGED into main"])
        self.assertEqual(self.prs(), [])

    def test_needs(self):
        old = (datetime.now() - timedelta(minutes=20)).isoformat()
        new = datetime.now().isoformat()
        needs = [{"id": "a", "kind": "question", "since": old, "text": "x"},
                 {"id": "b", "kind": "question", "since": new, "text": "x"},
                 {"id": "c", "kind": "plan-review", "since": new, "text": "x"},
                 {"id": "d", "kind": "question", "since": old, "text": "x", "answer": "y"}]
        features = [("9_f", time.time(), {"needs": needs}),
                    ("8_f", time.time(), {"stage": "closed", "needs": needs}),
                    ("7_f", time.time() - 200000, {"needs": needs})]
        self.watcher.needs(features)
        self.watcher.needs(features)
        self.assertEqual([line.split()[1:3] for line in self.lines], [["9_f", "a"], ["9_f", "c"]])

    def tree(self, features, *nodes):
        self.watcher.tree(json.dumps({"sessions": list(nodes)}), features)
        out, self.lines[:] = list(self.lines), []
        return out

    def test_session_blocked_over_ten_minutes(self):
        blocked = node("s1", "m3-12", "blocked")
        self.assertEqual(self.tree([], blocked), [])
        self.watcher.seen["b:s1"] -= 700
        self.assertEqual(self.tree([], blocked), ["SESSION m3-12 s1: blocked over 10 min"])
        self.assertEqual(self.tree([], blocked), [])

    def test_only_sessions_of_this_milestone_are_followed(self):
        features = [("13_f", 0, {"orchestrator": {"session": "o1"}})]
        self.tree(features, node("a", "m3-leader"), node("b", "m2-12"), node("c", "m3-12"),
                  node("o1", "x"), node("t", "13_f#task-1"))
        self.assertEqual(self.tree(features), ["SESSION m3-12 c: gone", "SESSION orch-13 o1: gone",
                                               "SESSION 13_f#task-1 t: gone"])

    def test_gone_is_quiet_after_handover_or_finish(self):
        running = [("12_f", 0, {"orchestrator": {"session": "new"}}), ("14_f", 0, {"stage": "release-ready"})]
        self.tree(running, node("old", "m3-12"), node("x", "m3-14"), node("new", "other"))
        self.assertEqual(self.tree(running, node("new", "other")), [])

    def test_mail_and_failed_commands(self):
        for output in (None, "", "no messages\n"):
            self.watcher.mail(output)
        self.watcher.prs(None)
        self.watcher.tree(None, [])
        self.assertEqual(self.lines, [])
        self.watcher.mail("1 from s\nMERGED: url\n")
        self.assertEqual(self.lines, ["MAIL 1 from s MERGED: url"])


class StartTest(unittest.TestCase):
    def test_feature_brief_takes_parameters(self):
        text = start.feature_brief("42", "m3", "S:P", "read the ADR")
        self.assertTrue(text.startswith("/flowy-feature github 42\n"))
        for needle in ("milestone m3", "--to S:P", "Issue #42", "- Context: read the ADR\n", "flowy away on"):
            self.assertIn(needle, text)
        self.assertNotIn("{{", text)

    def test_leader_brief_takes_parameters(self):
        text = start.leader_brief("m3", "Third", "/c", "/n.md", "OLD")
        for needle in ('milestone m3 "Third"', "/c", "/n.md", "session OLD"):
            self.assertIn(needle, text)
        self.assertNotIn("{{", text)
        self.assertNotIn("You replace", start.leader_brief("m3", "", "/c", "/n.md", ""))

    def test_label_and_issue_are_checked(self):
        for bad in ("m 3", "m_3", "a#1", "", "-x"):
            with self.assertRaises(flowy_leader.LeaderError):
                flowy_leader.label(bad)
        with mock.patch.object(flowy_leader, "leader_dir"), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(start.main(["feature", "--milestone", "m3", "1;rm"]), 1)
        self.assertIn("GitHub issue number", err.getvalue())

    def test_second_leader_needs_handover(self):
        with mock.patch.object(flowy_leader, "leader_dir"), mock.patch.object(start, "start") as launched, \
                mock.patch.object(flowy_leader, "agterm_env", return_value=["sock"]), \
                mock.patch.object(start, "named_sessions", return_value=[{"id": "OLD"}]), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(start.main(["leader", "--milestone", "m3"]), 1)
            launched.assert_not_called()
            self.assertIn("one leader per milestone", err.getvalue())
        with mock.patch.object(flowy_leader, "leader_dir", return_value=BIN), \
                mock.patch.object(start, "start") as launched, \
                mock.patch.object(flowy_leader, "agterm_env", return_value=["sock"]), \
                mock.patch.object(start, "named_sessions", return_value=[{"id": "OLD"}]):
            self.assertEqual(start.main(["leader", "--milestone", "m3", "--handover"]), 0)
        self.assertEqual(launched.call_args.args[0], "m3-leader")
        self.assertIn("session OLD", launched.call_args.args[2])


if __name__ == "__main__":
    unittest.main()
