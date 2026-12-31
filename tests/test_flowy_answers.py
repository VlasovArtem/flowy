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

    def test_partial_tail_does_not_swallow_next_record(self):
        (self.dir / "answers.jsonl").write_bytes(b'{"kind": "x"')
        self.assertTrue(flowy_answers.append(self.dir, self.rec(1)))
        records, bad = flowy_answers.read(self.dir)
        self.assertEqual((len(records), bad), (1, 1))

    def test_invalid_utf8_costs_one_line(self):
        flowy_answers.append(self.dir, self.rec(1))
        with open(self.dir / "answers.jsonl", "ab") as f:
            f.write(b'{"by": "\xff"}\n')
        flowy_answers.append(self.dir, self.rec(2))
        records, bad = flowy_answers.read(self.dir)
        self.assertEqual((len(records), bad), (2, 1))

    def test_session_cost_sums_split_snapshots(self):
        c = self.dir / "cost"
        c.mkdir()
        (c / "s1.json").write_text(json.dumps({"session_id": "s1", "models": {"m": {"usd": 1.5}}}))
        (c / "s1.step.json").write_text(json.dumps({"session_id": "s1", "models": {"m": {"usd": 0.5}}}))
        self.assertEqual(flowy_answers.session_cost(self.dir, ["s1"]), 2.0)
        self.assertIsNone(flowy_answers.session_cost(self.dir, ["s1", "s2"]))


if __name__ == "__main__":
    unittest.main()
