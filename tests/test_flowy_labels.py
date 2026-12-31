"""bin/flowy_labels.py: the label and comment helper of the AI plan approval (ADR 0073); gh is scripted."""
import copy
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_labels  # noqa: E402

LABEL = "plan-ai-approved"
OK = (True, "", "")


class ApplyLabelTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fdir = pathlib.Path(self._tmp.name) / "ws" / "features" / "f1"
        self.fdir.mkdir(parents=True)
        for target, kw in (("token_env", {"return_value": {"GH_TOKEN": "x"}}),
                           ("feature_workspace", {"return_value": ("ws", self.fdir.parent.parent)})):
            owner = flowy_labels.flowy_github if target == "token_env" else flowy_labels.flowy_config
            p = mock.patch.object(owner, target, **kw)
            p.start()
            self.addCleanup(p.stop)

    def run_label(self, st, gh, comment=None):
        before = copy.deepcopy(st)
        with mock.patch.object(flowy_labels, "_gh", autospec=True, side_effect=gh) as g:
            result = flowy_labels.apply_label(self.fdir, st, LABEL, comment, sleep=lambda s: None)
        self.assertEqual(st, before)
        return result, [c.args[0] for c in g.call_args_list], g

    def test_target_create_and_retry(self):
        edit = lambda n: ["issue", "edit", str(n), "--repo", "o/r", "--add-label", LABEL]
        with self.subTest("issue 5"):
            result, calls, g = self.run_label({"issue": 5, "ticket": "872", "github_repo": "o/r"},
                                              lambda *a, **k: OK, "the comment")
            self.assertTrue(result[0], result)
            self.assertEqual(calls[0], edit(5))
            self.assertEqual(calls[1][:5], ["issue", "comment", "5", "--repo", "o/r"])
            self.assertTrue(any("the comment" in (list(c.args[2:]) + list(c.kwargs.values())) for c in g.call_args_list))
        with self.subTest("no issue, numeric ticket"):
            result, calls, _ = self.run_label({"issue": None, "ticket": "872", "github_repo": "o/r"}, lambda *a, **k: OK)
            self.assertTrue(result[0], result)
            self.assertEqual(calls, [edit(872)])
        for name, st in (("jira ticket", {"issue": None, "ticket": "ABC-1", "github_repo": "o/r"}),
                         ("no ticket", {"issue": None, "ticket": None, "github_repo": "o/r"})):
            with self.subTest(name):
                result, calls, _ = self.run_label(st, lambda *a, **k: OK, "c")
                self.assertTrue(result[0], result)
                self.assertEqual(calls, [])
        with self.subTest("missing label is created"):
            seen = []

            def gh(argv, env, body=None):
                seen.append(argv)
                if argv[:2] == ["issue", "edit"] and seen.count(argv) == 1:
                    return False, "", "could not add label: 'plan-ai-approved' not found"
                return OK

            result, calls, _ = self.run_label({"issue": 5, "github_repo": "o/r"}, gh)
            self.assertTrue(result[0], result)
            self.assertEqual(calls, [edit(5), ["label", "create", LABEL, "--repo", "o/r"], edit(5)])
        with self.subTest("every call fails"):
            result, calls, _ = self.run_label({"issue": 5, "github_repo": "o/r"}, lambda *a, **k: (False, "", "boom"))
            self.assertEqual(result[0], False)
            self.assertIn("boom", result[1])
            self.assertEqual(len(calls), 3)


if __name__ == "__main__":
    unittest.main()
