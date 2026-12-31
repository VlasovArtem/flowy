"""bin/flowy_answers.py: the answers.jsonl writer and reader (task 2 of #878; ADR 0074)."""
import contextlib
import io
import json
import pathlib
import sys
import tempfile
import threading
import unittest

from tests.helpers import BIN

if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
import flowy_answers  # noqa: E402


class AnswersTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)

    def rec(self, n=0):
        return flowy_answers.plan_record("approved", f"by{n}", "sha" + str(n), "leader", [], None)

    def test_log_failure_only_warns(self):
        (self.dir / "answers.jsonl").mkdir()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIs(flowy_answers.append(self.dir, self.rec()), False)
        self.assertIn("answers.jsonl", err.getvalue())

    def test_parallel_appends(self):
        n, per = 8, 25
        results = []

        def work(i):
            for j in range(per):
                results.append(flowy_answers.append(self.dir, flowy_answers.plan_record(
                    "approved", f"t{i}", "x" * 3000 + str(j), "leader", [], None)))
        threads = [threading.Thread(target=work, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results, [True] * (n * per))
        lines = (self.dir / "answers.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), n * per)
        for line in lines:
            json.loads(line)
        self.assertEqual(flowy_answers.read(self.dir)[1], 0)


if __name__ == "__main__":
    unittest.main()
