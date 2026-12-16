"""Task dependencies on the board: plan parsing, readiness, waves (tui/board_model) and the screens."""
import json
import sys
import unittest

from tests.board_case import BoardCase
from tests.helpers import ROOT, write
from tests.test_board_screens import (open_feature, row_texts, screen_name, screen_text, settle, table,
                                      workspaces)

sys.path.insert(0, str(ROOT / "tui"))
import board_model  # noqa: E402
from board_model import plan_tasks, task_graph  # noqa: E402

try:
    import textual  # noqa: F401
except ImportError:
    board = None
else:
    import board
    from screens.feature import FeatureScreen

PLAN = """# Plan

## Tasks
| # | Task | Depends on | Base | Review | Branch |
|---|------|------------|------|--------|--------|
| 1 | one | - | main | fast | feature/x/1 |
| 2 | two | 1 | main | standard | b2 |
| 3 | three | 1, 2 | main | standard | b3 |
| 4 | four | 2 | main | standard | b4 |

## Other
| # | Task |
|---|------|
| 9 | not a task |
"""


def st(tasks, plan=None):
    """A state dict: tasks is {n: stage | (stage, depends)}."""
    out = {}
    for n, spec in tasks.items():
        stage, deps = spec if isinstance(spec, tuple) else (spec, None)
        out[str(n)] = {"stage": stage, "title": f"task {n}", **({} if deps is None else {"depends": deps})}
    return {"tasks": out, **({} if plan is None else {"_plan": plan})}


def chain_plan(*pairs):
    rows = "\n".join(f"| {n} | t{n} | {d} | main | fast | b{n} |" for n, d in pairs)
    return f"## Tasks\n| # | Task | Depends on | Base | Review | Branch |\n|---|---|---|---|---|---|\n{rows}\n"


class GraphTest(unittest.TestCase):
    def test_plan_tasks_parse(self):
        got = plan_tasks(PLAN)
        self.assertEqual(got["1"], {"deps": [], "base": "main", "review": "fast", "branch": "feature/x/1"})
        self.assertEqual(got["2"], {"deps": ["1"], "base": "main", "review": "standard", "branch": "b2"})
        self.assertEqual(got["3"]["deps"], ["1", "2"])
        self.assertEqual(got["4"]["deps"], ["2"])
        self.assertEqual(sorted(got), ["1", "2", "3", "4"])  # the table under "## Other" is not read
        self.assertEqual(plan_tasks(""), {})
        self.assertEqual(plan_tasks("# Plan\n\n## Goal\ntext\n"), {})

    def test_graph_fallback_plan(self):
        plan = chain_plan((1, "-"), (2, "1"), (3, "2"))
        g = task_graph(st({1: "merged", 2: "todo", 3: "todo"}), plan)
        self.assertEqual(g["tasks"]["2"]["deps"], ["1"])
        self.assertEqual(g["tasks"]["3"]["deps"], ["2"])
        self.assertEqual(g["tasks"]["1"]["deps"], [])
        # the plan text defaults to st["_plan"]
        self.assertEqual(task_graph(st({1: "merged", 2: "todo", 3: "todo"}, plan))["tasks"]["3"]["deps"], ["2"])
        # a hand-built state without _plan has no deps and does not raise
        self.assertEqual(task_graph(st({1: "todo"}))["tasks"]["1"]["deps"], [])

    def test_graph_state_wins_empty_list(self):
        plan = chain_plan((1, "-"), (2, "1"), (3, "2"), (4, "3"))
        state = st({1: "merged", 2: ("todo", []), 3: ("todo", [1]), 4: "todo"}, plan)
        g = task_graph(state)
        self.assertEqual(g["tasks"]["2"]["deps"], [])
        self.assertEqual(g["tasks"]["3"]["deps"], ["1"])
        self.assertEqual(g["tasks"]["4"]["deps"], ["3"])

    def test_ready_and_waits(self):
        g = task_graph(st({1: "merged", 2: ("todo", [1]), 3: ("todo", [2]), 4: "todo"}))
        self.assertEqual(g["tasks"]["2"]["status"], "ready")
        self.assertEqual(g["tasks"]["3"]["status"], "waits #2")
        self.assertEqual(g["tasks"]["4"]["status"], "ready")
        self.assertEqual(g["tasks"]["1"]["status"], "")
        g = task_graph(st({1: "released", 2: ("todo", [1])}))
        self.assertEqual(g["tasks"]["2"]["status"], "ready")
        g = task_graph(st({1: "todo", 2: "implementation", 3: ("todo", [2, 1])}))
        self.assertEqual(g["tasks"]["3"]["status"], "waits #1, #2")

    def test_closed_dep_blocks(self):
        g = task_graph(st({1: "closed", 2: ("todo", [1])}))
        self.assertEqual(g["tasks"]["2"]["status"], "blocked: #1 closed")
        self.assertNotEqual(g["tasks"]["2"]["status"], "ready")
        self.assertEqual(g["tasks"]["1"]["status"], "")
        self.assertEqual(g["blocked"], {"2": "#1 closed"})

    def test_waves(self):
        g = task_graph(st({1: "merged", 2: ("todo", [1]), 3: ("todo", [2]), 4: "todo", 5: ("todo", [2, 4])}))
        self.assertEqual(g["waves"], [["2", "4"], ["3", "5"]])
        self.assertEqual(g["tasks"]["2"]["wave"], 1)
        self.assertEqual(g["tasks"]["5"]["wave"], 2)

    def test_plan_heading_suffix_and_escaped_pipe(self):
        plan = ("## Tasks (2)\n| # | Task | Depends on | Base | Review | Branch |\n|---|---|---|---|---|---|\n"
                "| 1 | a \\| b | - | main | fast | b1 |\n| 2 | t | 1 | main | fast | b2 |\n")
        got = plan_tasks(plan)
        self.assertEqual(got["1"]["deps"], [])
        self.assertEqual(got["1"]["base"], "main")
        self.assertIn("2", got)

    def test_plan_deps_deduped(self):
        g = task_graph(st({1: "todo", 2: "todo"}, chain_plan((1, "-"), (2, "1, 1"))))
        self.assertEqual(g["tasks"]["2"]["deps"], ["1"])

    def test_waves_numeric_order(self):
        g = task_graph(st({10: "todo", 2: "todo", 1: "todo"}))
        self.assertEqual(g["waves"], [["1", "2", "10"]])

    def test_waves_no_deps(self):
        g = task_graph(st({1: "todo", 2: "implementation", 3: "failed"}))
        self.assertEqual(g["waves"], [["1", "2", "3"]])
        self.assertEqual(g["blocked"], {})

    def test_blocked_group(self):
        g = task_graph(st({1: "failed", 2: ("todo", [1]), 3: ("todo", [2]), 4: ("todo", [9]), 5: "stalled",
                           6: ("todo", [5]), 7: ("todo", [8]), 8: ("todo", [7])}))
        self.assertEqual(g["blocked"], {"2": "#1 failed", "3": "#1 failed", "4": "#9 unknown", "6": "#5 stalled",
                                        "7": "cycle", "8": "cycle"})
        self.assertEqual(g["waves"], [["1", "5"]])
        for n in "234678":
            self.assertIsNone(g["tasks"][n]["wave"], n)
            self.assertTrue(g["tasks"][n]["status"].startswith("blocked: "), n)
        self.assertEqual(g["tasks"]["3"]["status"], "blocked: #1 failed")
        self.assertEqual(g["tasks"]["1"]["status"], "ready")

    def test_blocked_stage_dep(self):
        g = task_graph(st({1: "blocked", 2: ("todo", [1])}))
        self.assertEqual(g["blocked"], {"2": "#1 blocked"})

    def test_no_tasks(self):
        self.assertEqual(task_graph({"tasks": {}}), {"tasks": {}, "waves": [], "blocked": {}})
        self.assertEqual(task_graph({})["waves"], [])


def feature(tasks, **extra):
    return {"alpha": {"feat": {"stage": "in-progress", "tasks": tasks, **extra}}}


def task(stage, depends=None, title=None):
    return {"stage": stage, "title": title or f"{stage} task", **({} if depends is None else {"depends": depends})}


def row_of(app, key):
    rows = row_texts(app)
    return rows[[r.key.value for r in table(app).ordered_rows].index(key)]


@unittest.skipIf(board is None, "needs textual")
class FeatureScreenDepsTest(BoardCase):
    async def test_feature_screen_deps_column(self):
        spec = feature({"1": task("merged", []), "2": task("todo", [1]), "3": task("todo", [2]),
                        "4": task("todo")})
        with workspaces(spec):
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                self.assertEqual(screen_name(app), "FeatureScreen")
                self.assertIn("Deps", screen_text(app))
                self.assertIn("Ready", screen_text(app))
                self.assertEqual([str(c.label) for c in table(app).columns.values()][4:6], ["Deps", "Ready"])
                r2, r3, r4, r1 = (row_of(app, f"t:{n}") for n in "2341")
                self.assertIn("#1", r2)
                self.assertIn("ready", r2)
                self.assertIn("#2", r3)
                self.assertIn("waits #2", r3)
                self.assertEqual(table(app).get_row("t:4")[4].plain, "-")
                self.assertEqual(table(app).get_row("t:1")[4].plain, "-")
                self.assertIn("ready", r4)
                self.assertNotIn("#", r1)  # the task number cell has no "#": no deps shown
                self.assertNotIn("ready", r1)
                self.assertNotIn("waits", r1)
                for key in (r.key.value for r in table(app).ordered_rows):
                    self.assertEqual(len(table(app).get_row(key)), len(FeatureScreen.COLUMNS), key)

    async def test_feature_screen_reads_plan(self):
        spec = feature({"1": task("merged"), "2": task("todo"), "3": task("todo")})
        with workspaces(spec) as root:
            write(root, "alpha/features/feat/1_plan.md", chain_plan((1, "-"), (2, "1"), (3, "2")))
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await open_feature(pilot)
                r3 = row_of(pilot.app, "t:3")
                self.assertIn("#2", r3)
                self.assertIn("waits #2", r3)
                self.assertIn("ready", row_of(pilot.app, "t:2"))

    async def test_feature_screen_implementation_ready_cell_empty(self):
        spec = feature({"1": task("merged"), "2": task("implementation", [1])})
        with workspaces(spec):
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await open_feature(pilot)
                self.assertEqual(table(pilot.app).get_row("t:2")[5].plain, "")

    async def test_feature_screen_blocked_ready_cell(self):
        spec = feature({"1": task("failed"), "2": task("todo", [1])})
        with workspaces(spec):
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await open_feature(pilot)
                self.assertIn("blocked: #1 failed", row_of(pilot.app, "t:2"))

    def deps_spec(self):
        return feature({"1": task("merged", []), "2": task("todo", [1], "second"), "3": task("todo", [2], "third"),
                        "4": task("todo", None, "fourth"), "5": task("failed", None, "fifth"),
                        "6": task("todo", [5], "sixth")})

    async def test_deps_screen_key_D(self):
        with workspaces(self.deps_spec()):
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                await pilot.press("D")
                await settle(pilot)
                self.assertEqual(screen_name(app), "DepsScreen")
                text = screen_text(app)
                for want in ("wave 1", "wave 2", "blocked", "#6", "#5 failed", "To Do"):
                    self.assertIn(want, text)
                lines = text.splitlines()
                at = {w: next(i for i, line in enumerate(lines) if w in line) for w in ("wave 1", "wave 2", "blocked")}
                line_of = {n: next(i for i, line in enumerate(lines) if f"#{n} " in line and title in line)
                           for n, title in (("2", "second"), ("3", "third"), ("4", "fourth"), ("6", "sixth"))}
                self.assertLess(at["wave 1"], line_of["2"])
                self.assertLess(line_of["4"], at["wave 2"])
                self.assertLess(at["wave 2"], line_of["3"])
                self.assertLess(line_of["3"], at["blocked"])
                self.assertLess(at["blocked"], line_of["6"])
                await pilot.press("escape")
                await settle(pilot)
                self.assertEqual(screen_name(app), "FeatureScreen")
                await pilot.press("g")
                await settle(pilot)
                self.assertEqual(screen_name(app), "FeatureScreen")

    async def test_deps_screen_hostile_titles_are_plain(self):
        spec = feature({"1": task("todo", None, "[red]x[/] [link=file:///etc]y")})
        with workspaces(spec):
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await open_feature(pilot)
                await pilot.press("D")
                await settle(pilot)
                self.assertEqual(screen_name(pilot.app), "DepsScreen")
                self.assertIn("[red]x[/] [link=file:///etc]y", screen_text(pilot.app))

    async def test_deps_screen_no_open_tasks(self):
        spec = feature({"1": task("merged"), "2": task("released")})
        with workspaces(spec):
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await open_feature(pilot)
                await pilot.press("D")
                await settle(pilot)
                app = pilot.app
                self.assertEqual(screen_name(app), "DepsScreen")
                text = screen_text(app)
                self.assertIn("no open tasks", text)
                self.assertNotIn("wave 1", text)
                self.assertNotIn("blocked", text)


if __name__ == "__main__":
    unittest.main()
