"""The usage text and the zsh completion name the flags of `flowy tick`."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TickUsageTest(unittest.TestCase):
    def test_help_names_task_and_wait(self):
        with tempfile.TemporaryDirectory() as home:
            run = subprocess.run([str(ROOT / "bin" / "flowy"), "--help"],
                                 env={**os.environ, "HOME": home},
                                 capture_output=True, text=True, timeout=30)
        output = run.stdout + run.stderr
        self.assertIn("tick <feature> --task <n>", output)
        self.assertIn("tick <feature> --wait <n>", output)
        self.assertRegex(output, r"tick <feature> --wait +wait for the feature")
        # the usage is a line range of the header comment: its end must not be cut off
        self.assertIn("(AskUserQuestion in the session)", output)

    def test_completion_offers_task_and_wait(self):
        text = (ROOT / "completions" / "_flowy").read_text()
        _, found, rest = text.partition("\n    tick)")
        self.assertTrue(found, "no tick) case in completions/_flowy")
        case, end, _ = rest.partition(";;")
        self.assertTrue(end, "the tick) case is not closed with ;;")
        self.assertIn("--task[", case)
        self.assertIn("--wait[", case)
        self.assertIn("task number", case)
        self.assertRegex(case, r"--wait\[[^\]]*\]::task number")  # two colons: the number is optional


    def test_completions_pr_round(self):
        with tempfile.TemporaryDirectory() as home:
            run = subprocess.run([str(ROOT / "bin" / "flowy"), "--help"],
                                 env={**os.environ, "HOME": home},
                                 capture_output=True, text=True, timeout=30)
        output = run.stdout + run.stderr
        for needle in ("--pr-round", "--only", "--escalate"):
            self.assertIn(needle, output)
        text = (ROOT / "completions" / "_flowy").read_text()
        _, found, rest = text.partition("\n    tick)")
        self.assertTrue(found, "no tick) case in completions/_flowy")
        case, _, _ = rest.partition(";;")
        for needle in ("--pr-round[", "--only[", "--escalate["):
            self.assertIn(needle, case)
        state = (ROOT / "completions" / "_flowy-state").read_text()
        for needle in ("claim-next", "claim-refuse", "flow-pr-round"):
            self.assertIn(needle, state)


if __name__ == "__main__":
    unittest.main()
