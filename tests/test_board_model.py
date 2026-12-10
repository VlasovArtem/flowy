"""tui/board_model.py (pure, no Textual or rich needed) and the flowy-state allowlist of tui/agterm.py."""
import json
import pathlib
import re
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import ROOT, write

sys.path.insert(0, str(ROOT / "tui"))
import agterm  # noqa: E402
import board_model  # noqa: E402

TAG = re.compile(r"\[[a-zA-Z@/#]")


def state(name, stage, needs=(), tasks=()):
    return {"feature": name, "stage": stage, "needs": list(needs),
            "tasks": {str(i): {"stage": s} for i, s in enumerate(tasks, 1)}}


def need(i):
    return {"id": f"n{i}", "text": f"question {i}", "task": None}


class ModelTest(unittest.TestCase):
    def test_workspaces_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            write(root, "a/flowy.yaml", "repo: /src/a\n")
            write(root, "b/flowy.yaml", "repo: /src/b\n")
            for st, usd in (
                (state("asks", "in-progress", needs=[need(1), need(2)]), 1.0),
                (state("broken", "in-progress", tasks=["failed", "blocked", "stalled", "todo"]), 2.0),
                (state("plans", "planning"), 0.5),
                (state("runs", "in-progress", tasks=["implementation"]), 0.25),
                (state("waits", "todo"), None),
                (state("ships", "release-ready"), None),
                (state("gone", "released"), None),
                (state("dropped", "closed"), None),
            ):
                write(root, f"a/features/{st['feature']}/state.json", json.dumps(st))
                if usd is not None:
                    write(root, f"a/features/{st['feature']}/cost/x.json", json.dumps({"usd": usd}))
            write(root, "b/features/asks/state.json", json.dumps(state("asks", "todo")))
            calls = []

            def yq(path, expr):
                calls.append((pathlib.Path(path), expr))
                if pathlib.Path(path).parent.name != "a":
                    return ""  # what _yq gives on any error
                if "tracker" in expr:
                    return "github"
                if "github" in expr:
                    return "owner/a"
                return "/src/a" if expr.startswith(".repo") else ""

            with mock.patch.object(board_model, "WORKSPACES", root), mock.patch.object(board_model, "_yq", yq):
                got = {w["name"]: w for w in board_model.load_workspaces()}

            self.assertEqual(set(got), {"a", "b"})
            a, b = got["a"], got["b"]
            self.assertEqual((a["dir"], a["tracker"], a["github_repo"], a["repo"]),
                             (root / "a", "github", "owner/a", "/src/a"))
            self.assertEqual([st["_github_repo"] for st in a["features"]], ["owner/a"] * len(a["features"]))
            self.assertTrue(a["features"], "the repo fallback needs a feature to attach to")
            self.assertEqual((b["tracker"], b["github_repo"], b["repo"]), ("none", "", ""))
            self.assertEqual(len(calls), len(set(calls)), "each yq key is read once per workspace")
            # no workspace prefix on feature names; the owning workspace is recorded instead
            self.assertEqual([f["feature"] for f in b["features"]], ["asks"])
            self.assertEqual({f["_ws"] for f in a["features"]}, {"a"})
            self.assertEqual(len(a["features"]), 8)

            counts = board_model.workspace_counts(a["features"])
            self.assertEqual({k: counts[k] for k in ("blocked", "processing", "open", "ready")},
                             {"blocked": 2, "processing": 2, "open": 1, "ready": 1})
            self.assertAlmostEqual(counts["cost"], 3.75)
            self.assertEqual(counts["inbox"], 5)  # two needs and one failed, one blocked, one stalled task
            empty = board_model.workspace_counts([])
            self.assertEqual([empty[k] for k in ("blocked", "processing", "open", "ready", "cost", "inbox")], [0] * 6)

    def test_feature_group(self):
        answered = {**need(1), "answer": "yes", "answered": "2026-01-01T10:00:00"}
        cases = [
            ("planning", (), (), "processing"),
            ("decomposition", (), (), "processing"),
            ("in-progress", (), ("implementation", "merged", "closed"), "processing"),
            ("todo", (), (), "open"),
            ("?", (), (), "open"),
            ("specs", (), (), "open"),  # legacy state.md phase
            ("release-ready", (), ("release-ready",), "ready"),
            ("released", (), (), "hidden"),
            ("closed", (), (), "hidden"),
            ("released", (need(1),), ("failed",), "hidden"),
            ("closed", (need(1),), (), "hidden"),
            ("todo", (need(1),), (), "blocked"),
            ("in-progress", (answered,), (), "blocked"),
            ("release-ready", (need(1),), (), "blocked"),
            ("in-progress", (), ("todo", "failed"), "blocked"),
            ("in-progress", (), ("blocked",), "blocked"),
            ("planning", (), ("stalled",), "blocked"),
        ]
        for stage, needs, tasks, group in cases:
            with self.subTest(stage=stage, needs=len(needs), tasks=tasks):
                self.assertEqual(board_model.feature_group(state("f", stage, needs, tasks)), group)

    def test_task_group(self):
        groups = {"failed": ("failed", "blocked", "stalled"),
                  "active": ("todo", "implementation", "ai-review", "pr-review", "testing", "release-ready"),
                  "merged": ("merged", "released"),
                  "hidden": ("closed",)}
        self.assertEqual(sorted(s for stages in groups.values() for s in stages), sorted(board_model.TASK_STAGES))
        for group, stages in groups.items():
            for stage in stages:
                with self.subTest(stage=stage):
                    self.assertEqual(board_model.task_group({"stage": stage}), group)

    def test_timeline_cells(self):
        steps = ["todo", "implementation", "ai-review", "pr-review", "testing", "merged", "released"]
        self.assertEqual(board_model.TIMELINE, steps)
        labels = [board_model.LABEL[s] for s in steps]

        def cells(current, labels=labels):
            return [(label, "done" if i < current else "current" if i == current else "todo")
                    for i, label in enumerate(labels)]

        for stage in ("todo", "pr-review", "merged", "released"):
            with self.subTest(stage=stage):
                got = board_model.timeline({"stage": stage})
                self.assertEqual([tuple(c) for c in got], cells(steps.index(stage)))
        # a stage off the timeline takes the place of the current step; implementation when unknown
        for stage in ("failed", "blocked", "stalled", "closed"):
            with self.subTest(stage=stage):
                replaced = [labels[0], board_model.LABEL[stage], *labels[2:]]
                got = board_model.timeline({"stage": stage})
                self.assertEqual([tuple(c) for c in got], cells(1, replaced))

        with self.subTest(stage="failed with a PR"):
            replaced = [*labels[:3], board_model.LABEL["failed"], *labels[4:]]
            got = board_model.timeline({"stage": "failed", "pr": 7})
            self.assertEqual([tuple(c) for c in got], cells(3, replaced))
        with self.subTest(stage="release-ready"):
            replaced = [*labels[:5], board_model.LABEL["release-ready"], *labels[6:]]
            got = board_model.timeline({"stage": "release-ready"})
            self.assertEqual([tuple(c) for c in got], cells(5, replaced))

    def test_needs_of_closed_tasks_are_hidden(self):
        hidden, shown = {**need(1), "task": "1"}, {**need(2), "task": "2"}
        only_hidden = state("a", "in-progress", needs=[hidden], tasks=["closed", "todo"])
        self.assertEqual(board_model.open_needs(only_hidden), [])
        self.assertEqual(board_model.needs_for(only_hidden, "1"), [])
        self.assertEqual(board_model.feature_group(only_hidden), "processing")
        self.assertEqual(board_model.workspace_counts([only_hidden])["inbox"], 0)
        mixed = state("b", "in-progress", needs=[hidden, shown, need(3)], tasks=["closed", "todo"])
        self.assertEqual(board_model.open_needs(mixed), [shown, need(3)])
        self.assertEqual(board_model.feature_group(mixed), "blocked")
        self.assertEqual(board_model.workspace_counts([mixed])["inbox"], 2)

    def test_jump_refuses_dead_session(self):
        def snapshot(command_wait, foreground):
            return {"SID": {"id": "sid", "window": None, "commandWait": command_wait, "foreground": foreground}}
        with mock.patch.object(agterm, "agterm", return_value={}) as call:
            self.assertFalse(agterm.jump("sid", snapshot(True, [])))
            self.assertFalse(agterm.jump("sid", {}))
            self.assertFalse(agterm.jump(None, {}))
            call.assert_not_called()
            self.assertTrue(agterm.jump("sid", snapshot(True, ["claude"])))
            call.assert_called_once_with("session", "select", "--target", "sid")

    def test_esc_untrusted_markup(self):
        s = "[red]x[/] [link=file:///etc]y"
        for text in (s, r"\[red]x", r"\\[/]", "[B]x[@click=quit]y[#fff]z", "plain [1] text", "trailing \\"):
            with self.subTest(text=text):
                out = board_model.esc(text)
                tags = list(TAG.finditer(out))
                self.assertEqual(len(tags), len(TAG.findall(text)))
                for m in tags:
                    slashes = len(out[:m.start()]) - len(out[:m.start()].rstrip("\\"))
                    self.assertEqual(slashes % 2, 1, f"unescaped tag in {out!r}")
        self.assertEqual(board_model.esc("plain [1] text"), "plain [1] text")
        self.assertEqual(board_model.esc(7), "7")
        cell = board_model.stage_cell({"stage": "[red]x"}, {}, True, board_model.DEFAULT_STALE_AFTER)
        self.assertEqual(cell, board_model.esc("[red]x"))
        for text in (s, "trailing \\"):
            with self.subTest("rich", text=text):
                try:
                    from rich.markup import escape
                    from rich.text import Text
                except ImportError:
                    self.skipTest("rich is not installed")
                self.assertEqual(board_model.esc(text), escape(text))
                self.assertEqual(Text.from_markup(f"[b]{board_model.esc(text)}[/]").plain, text)

    def test_run_flowy_state_allowlist(self):
        fdir = pathlib.Path("/tmp/features/f")
        script = str(ROOT / "bin" / "flowy-state")
        with mock.patch.object(agterm.subprocess, "run") as run:
            for cmd in ("need", "stage", "task", "done", "--help", ""):
                with self.subTest(cmd=cmd), self.assertRaises(ValueError):
                    agterm.run_flowy_state(fdir, cmd, "x")
            run.assert_not_called()

            self.assertIs(agterm.run_flowy_state(fdir, "sync"), run.return_value)
            self.assertEqual(run.call_args.args[0], [script, str(fdir), "sync"])
            self.assertEqual(run.call_args.kwargs.get("timeout"), 60)
            self.assertFalse(run.call_args.kwargs.get("shell", False))

            agterm.run_flowy_state(fdir, "answer", "n1", "--", "--sent", timeout=5)
            self.assertEqual(run.call_args.args[0], [script, str(fdir), "answer", "n1", "--", "--sent"])
            self.assertEqual(run.call_args.kwargs.get("timeout"), 5)
        self.assertEqual(agterm.ALLOWED_STATE_CMDS, {"sync", "release", "close", "answer", "request", "orchestrator"})


if __name__ == "__main__":
    unittest.main()
