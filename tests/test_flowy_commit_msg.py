import os
import unittest

from tests.helpers import run_env, git_repo

ENV = {k: v for k, v in os.environ.items() if k != "FLOWY_WS"}


class FlowyCommitMsgTest(unittest.TestCase):
    def setUp(self):
        self.tmp = git_repo()  # not a workspace repo: `flowy ws` fails, so the default applies
        self.addCleanup(self.tmp.cleanup)

    def go(self, *args):
        return run_env("flowy-commit-msg", *args, cwd=self.tmp.name, env=ENV)

    def test_default_template(self):
        code, out, _ = self.go("--type", "feat", "--scope", "spec-lint", "--ticket", "adr-0009", "--summary", "add script")
        self.assertEqual((code, out), (0, ["feat(spec-lint): adr-0009 | add script"]))

    def test_custom_template(self):
        code, out, _ = self.go("--template", "[{ticket}] {type}: {summary}", "--type", "fix", "--ticket", "PROJ-1", "--summary", "a  b")
        self.assertEqual((code, out), (0, ["[PROJ-1] fix: a b"]))

    def test_empty_scope_and_ticket_dropped(self):
        code, out, _ = self.go("--type", "docs", "--summary", "notes")
        self.assertEqual((code, out), (0, ["docs: notes"]))

    def test_empty_ticket_drops_brackets(self):
        code, out, _ = self.go("--template", "[{ticket}] {summary}", "--type", "x", "--summary", "s")
        self.assertEqual((code, out), (0, ["s"]))
        code, out, _ = self.go("--template", "[{ticket}] {summary}", "--type", "x", "--ticket", "K-1", "--summary", "s")
        self.assertEqual((code, out), (0, ["[K-1] s"]))

    def test_unknown_placeholder_errors(self):
        code, out, err = self.go("--template", "{type} {oops}", "--type", "x", "--summary", "s")
        self.assertEqual(code, 2)
        self.assertEqual(out, [])
        self.assertTrue(err.startswith("ERROR") and "{oops}" in err and "Traceback" not in err)

    def test_blank_summary_errors(self):
        code, _, err = self.go("--type", "x", "--summary", "  ")
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("ERROR"))
