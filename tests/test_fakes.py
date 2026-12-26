"""The shared state builders and fakes of tests/fakes.py: deterministic defaults and independent mutable data."""
import copy
import threading
import unittest

from tests import fakes


class BuilderDefaultsTest(unittest.TestCase):
    def test_feature_defaults(self):
        s = fakes.feature_state()
        self.assertEqual(s, {"feature": fakes.DEFAULT_FEATURE, "stage": "in-progress", "needs": [], "requests": [],
                             "tasks": {}})

    def test_feature_tasks_keyed_by_string(self):
        s = fakes.feature_state({1: fakes.task("done")}, stage="done", extra_key=3)
        self.assertEqual(s["tasks"], {"1": {"stage": "done"}})
        self.assertEqual((s["stage"], s["extra_key"]), ("done", 3))

    def test_task_state(self):
        t = fakes.task_state(2, "implementation", depends=(1,), pr=102, attempt=2)
        self.assertEqual((t["n"], t["stage"], t["depends"], t["pr"], t["attempt"]), (2, "implementation", [1], 102, 2))
        self.assertNotIn("pr", fakes.task_state())

    def test_event_is_deterministic(self):
        self.assertEqual(fakes.event(), fakes.event())
        self.assertEqual(fakes.event("x", 3, why="y"), {"at": fakes.DEFAULT_TIME, "kind": "x", "task": 3, "why": "y"})
        self.assertNotIn("task", fakes.event())

    def test_agent_state(self):
        self.assertEqual(fakes.agent_state(), {"kind": "implement", "task": 1, "status": "running"})
        a = fakes.agent_state("review", 4, "done", pid=7, session="s", note="n")
        self.assertEqual((a["pid"], a["session"], a["note"], a["status"]), (7, "s", "n", "done"))


class BuilderIsolationTest(unittest.TestCase):
    def test_each_call_is_independent(self):
        for build in (fakes.feature_state, fakes.task_state, fakes.event, fakes.agent_state):
            a, b = build(), build()
            self.assertIsNot(a, b)
            snapshot = copy.deepcopy(b)
            a["mutated"] = True
            for v in a.values():
                if isinstance(v, list):
                    v.append("x")
                elif isinstance(v, dict):
                    v["x"] = 1
            self.assertEqual(b, snapshot, build.__name__)

    def test_input_tasks_are_not_shared(self):
        t = fakes.task("todo")
        s = fakes.feature_state({1: t})
        s["tasks"]["1"]["stage"] = "done"
        self.assertEqual(t["stage"], "todo")

    def test_depends_list_is_copied(self):
        deps = [1]
        t = fakes.task_state(2, depends=deps)
        t["depends"].append(9)
        self.assertEqual(deps, [1])

    def test_repeated_runs_give_equal_results(self):
        first = [fakes.feature_state({1: fakes.task("done")}) for _ in range(50)]
        self.assertTrue(all(s == first[0] for s in first))
        self.assertEqual(len({id(s["tasks"]) for s in first}), 50)

    def test_parallel_builds_do_not_interfere(self):
        out, errors = [], []

        def work(i):
            try:
                s = fakes.feature_state({i: fakes.task_state(i)})
                for _ in range(200):
                    s["tasks"][str(i)]["depends"].append(i)
                out.append((i, len(s["tasks"][str(i)]["depends"])))
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        self.assertEqual(sorted(out), [(i, 200) for i in range(8)])


class FakeAdapterTest(unittest.TestCase):
    def test_clock_never_goes_back(self):
        c = fakes.FakeClock(5)
        c.advance(-3)
        c.sleep(2)
        self.assertEqual(c.monotonic(), 7.0)

    def test_scripted_adapter_order_and_errors(self):
        a = fakes.ScriptedAdapter(1, lambda x: x * 2, ValueError("boom"))
        self.assertEqual(a(0), 1)
        self.assertEqual(a(4), 8)
        with self.assertRaises(ValueError):
            a()
        with self.assertRaises(AssertionError):
            a()
        self.assertEqual(len(a.calls), 4)

    def test_adapters_do_not_share_responses(self):
        a, b = fakes.FakeAgent(1), fakes.FakeAgent(1)
        a()
        self.assertEqual(b(), 1)


if __name__ == "__main__":
    unittest.main()
