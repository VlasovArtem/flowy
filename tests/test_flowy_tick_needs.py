"""`flowy tick <feature>` raises, applies and closes the needs `dep-<m>` and `budget` (ADR 0038, 0040).

A closed dependency of a task that has not started raises the polled need `dep-<m>`; the budget stop raises `budget`.
Only the exact option text of an answer acts; any other answer asks again. `claim-next` stops automatic picks over
the budget and its dry run reports the work of the pass. Fake agents and `gh` are those of tests/tick_case.py.

Real processes: one budget path and the cost read outside the state lock. The decisions are in test_flowy_tick_pass_unit (tests.tick_world)."""
import fcntl
import json
import subprocess
import time
import unittest

from tests import tick_case
from tests.state_helper import read_state

DROP, CLOSE = "drop dependency", "close task 2"
KEEP, NOCHECK = "keep it stopped", "start tasks without the budget check"
RAISE92 = "raise the budget to $92"


class NeedsTest(tick_case.TickCase):
    # --- helpers

    def whole_state(self):
        return read_state(self.feature)

    def needs(self, prefix=""):
        return [n for n in self.whole_state()["needs"] if n["id"].startswith(prefix)]

    def need(self, need_id):
        found = [n for n in self.needs() if n["id"] == need_id]
        self.assertLessEqual(len(found), 1, found)
        return found[0] if found else None

    def budget(self, usd):
        self.state("init", "--title", "Demo", "--budget", str(usd))

    def cost(self, usd, task=1):
        """A cost snapshot of `usd` under tasks/<task>/cost."""
        folder = self.feature / "tasks" / str(task) / "cost"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "s1.json").write_text(json.dumps({"session_id": "s1", "step": "branch",
                                                    "models": {"claude-sonnet-5-5": {"usd": usd}}}))

    def started(self, n):
        task = self.tstate(n)
        return task.get("runner") == "tick" and task.get("attempt") == 1 and bool(task.get("flow"))

    def over_budget(self, limit=60, cost=91):
        """Budget `limit`, cost `cost`, task 2 ready."""
        self.behave(branch=["wait"])
        self.add_task(2)
        self.budget(limit)
        self.cost(cost)

    # --- dep-<m>

    # --- budget

    def test_raise_budget_resumes(self):
        self.over_budget()
        self.tick()
        self.state("answer", "budget", RAISE92)
        self.tick()
        self.assertEqual(self.whole_state()["budget_usd"], 92)
        self.assertIsNone(self.need("budget"), self.needs())
        self.assertTrue(self.started(2), self.tstate(2))

    def test_cost_read_before_lock(self):
        self.add_task(2)
        self.budget(60)
        marker = self.t / "cost-read"
        (self.fh / "bin" / "flowy-cost.py").unlink()  # the copy is read-only
        (self.fh / "bin" / "flowy-cost.py").write_text(
            "import pathlib, time\n"
            "def summarize(d):\n"
            f"    pathlib.Path({str(marker)!r}).write_text('x')\n"
            "    time.sleep(0.5)\n"
            "    return {'total': 0}\n")
        p = subprocess.Popen([str(self.fh / "bin" / "flowy-state"), str(self.feature), "claim-next"], cwd=self.repo,
                             env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        end = time.monotonic() + 10
        while not marker.exists() and p.poll() is None and time.monotonic() < end:
            time.sleep(0.01)
        if not marker.exists():
            self.fail("the cost was never read: " + str(p.communicate()))
        self.assertIsNone(p.poll(), "the cost read ended before it was probed")
        with open(self.feature / ".state.lock", "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises while the state lock is held
            except BlockingIOError:
                self.fail("the state lock is held during the cost read")
        out, err = p.communicate(timeout=tick_case.WAIT)
        self.assertEqual(p.returncode, 0, err)


if __name__ == "__main__":
    unittest.main()
