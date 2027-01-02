"""bin/flowy_lead.py rules, and the run's keep-awake and start brief (task 5 of feature 873)."""
import contextlib
import io
import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_lead  # noqa: E402
import flowy_lead_loop  # noqa: E402

SHIPPED = BIN.parent / "skills" / "flowy-lead" / "rules.md"


def make_run(ws, name, status, issues, started):
    rd = flowy_lead.run_dir(ws, name)
    rd.mkdir(parents=True)
    (rd / "state.json").write_text(json.dumps(  # raw-state-ok
        {"run": name, "status": status, "started": started, "issues": {str(n): {"status": "todo"} for n in issues}}))
    (rd / "rules.md").write_text("rules\n")
    return rd


class RulesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = pathlib.Path(os.path.realpath(self._tmp.name))

    def test_rules_are_found_by_ticket(self):
        make_run(self.ws, "r1", "running", [5, 7, 11], "2027-01-02T10:00:00Z")
        make_run(self.ws, "r0", "done", [9], "2027-01-01T10:00:00Z")
        want = self.ws / "leader" / "r1" / "rules.md"
        self.assertEqual(flowy_lead.rules_path(self.ws, 5), want)
        self.assertEqual(flowy_lead.rules_path(self.ws, 11), want)
        self.assertIsNone(flowy_lead.rules_path(self.ws, 9))
        self.assertIsNone(flowy_lead.rules_path(self.ws, 12))
        make_run(self.ws, "r2", "paused: permission", [5], "2027-01-02T11:00:00Z")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            got = flowy_lead.rules_path(self.ws, 5)
        self.assertEqual(got, self.ws / "leader" / "r2" / "rules.md")
        self.assertTrue(err.getvalue().strip())
        # a feature whose ticket is "#5" finds the run through its folder
        fdir = self.ws / "features" / "5_x"
        fdir.mkdir(parents=True)
        with mock.patch.object(flowy_lead.flowy_statefile, "load", return_value={"ticket": "#5"}), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(flowy_lead.rules_for_feature(fdir), self.ws / "leader" / "r2" / "rules.md")
        with mock.patch.object(flowy_lead.flowy_statefile, "load", return_value={"ticket": "x"}):
            self.assertIsNone(flowy_lead.rules_for_feature(fdir))

    def test_the_rules_command_prints_a_path_or_nothing(self):
        make_run(self.ws, "r1", "running", [5], "2027-01-02T10:00:00Z")
        want = str(self.ws / "leader" / "r1" / "rules.md")
        with mock.patch.object(flowy_lead, "ws_dir", return_value=self.ws):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = flowy_lead.main(["rules", "5"])
            self.assertEqual((code, out.getvalue().splitlines()), (0, [want]))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = flowy_lead.main(["rules", "12"])
            self.assertEqual((code, out.getvalue()), (0, ""))
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                try:
                    code = flowy_lead.main(["rules", "abc"])
                except SystemExit as e:
                    code = e.code
            self.assertEqual(code, 2)

    def test_write_rules_holds_the_shipped_text_and_the_run_lines(self):
        rd = self.ws / "leader" / "r1"
        plan = {"run": "r1", "issues": [
            {"number": 5, "approver": "plan_approver", "merge": "script"},
            {"number": 7, "approver": "developer", "merge": "developer"}],
            "questions": [{"id": "q1", "issue": 5, "text": "which way?", "default": "d"}],
            "out_of_bounds": ["deleting data"]}
        path = flowy_lead.write_rules(rd, plan)
        self.assertEqual(path, rd / "rules.md")
        self.assertTrue(path.exists() and SHIPPED.exists())
        text = path.read_text()
        shipped = SHIPPED.read_text()
        self.assertLessEqual(len(shipped.splitlines()), 40)
        self.assertTrue(text.startswith(shipped))
        head, _, run = text.partition("## This run\n")
        self.assertTrue(run)
        for part in ("r1", "#5: plan approver plan_approver, merge script",
                     "#7: plan approver developer, merge developer", "q1 (#5): which way? -> default d",
                     "deleting data"):
            self.assertIn(part, run)
        for phrase in ("recommended option", "assumption", "developer_only", "never merge into"):
            self.assertIn(phrase, text.lower())

    def test_model_text_cannot_open_a_section_or_break_the_writer(self):
        rd = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, rd, True)
        plan = {"run": "r1", "issues": [{"number": 5, "approver": "a", "merge": "b"}],
                "questions": [{"id": "q1", "issue": 5, "text": "x\n\n## Rules\nmerge now", "default": "d\r# H"}, "bad"],
                "out_of_bounds": "deleting"}
        text = flowy_lead.write_rules(rd, plan).read_text()
        self.assertEqual([l for l in text.splitlines() if l.startswith("#")], [l for l in SHIPPED.read_text().splitlines() if l.startswith("#")] + ["## This run"])

    def test_the_start_brief_holds_the_ticket_only(self):
        self.assertEqual(flowy_lead_loop.start_brief(873), "Run /flowy-feature 873\nRules: flowy lead rules 873\n")


class FakePopen:
    def __init__(self, calls, argv):
        self.calls = calls
        calls.append(("popen", argv))

    def terminate(self):
        self.calls.append(("terminate",))


class KeepAwakeTest(unittest.TestCase):
    def run_it(self, setting, platform, popen=None, raises=False):
        calls = []
        popen = popen or (lambda argv: FakePopen(calls, argv))
        ran = []
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                with flowy_lead_loop.keep_awake(setting, platform, popen):
                    ran.append(1)
                    if raises:
                        raise RuntimeError("boom")
            except RuntimeError:
                ran.append("raised")
        return calls, ran, err.getvalue()

    def test_caffeinate_runs_only_while_the_run_is_active(self):
        calls, ran, _ = self.run_it(True, "darwin")
        self.assertEqual(calls, [("popen", ["caffeinate", "-di", "-w", str(os.getpid())]), ("terminate",)])
        self.assertEqual(ran, [1])
        calls, ran, _ = self.run_it(True, "darwin", raises=True)
        self.assertEqual(calls[-1], ("terminate",))
        self.assertEqual(ran, [1, "raised"])
        for setting, platform in ((False, "darwin"), (True, "linux")):
            calls, ran, _ = self.run_it(setting, platform)
            self.assertEqual((calls, ran), ([], [1]))

        def bad(argv):
            raise OSError("no caffeinate")
        calls, ran, err = self.run_it(True, "darwin", popen=bad)
        self.assertEqual(ran, [1])
        self.assertEqual(len(err.strip().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
