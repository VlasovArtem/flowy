"""tui/board_model.py (pure, no Textual or rich needed) and the flowy-state allowlist of tui/agterm.py."""
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import ROOT, write
from tests.state_helper import write_state

sys.path.insert(0, str(ROOT / "tui"))
import agterm  # noqa: E402
import board_model  # noqa: E402
import flowy_statefile  # noqa: E402
import flowy_waiters  # noqa: E402

TAG = re.compile(r"\[[a-zA-Z@/#]")


def state(name, stage, needs=(), tasks=()):
    return {"feature": name, "stage": stage, "needs": list(needs),
            "tasks": {str(i): {"stage": s} for i, s in enumerate(tasks, 1)}}


def need(i):
    return {"id": f"n{i}", "text": f"question {i}", "task": None}


class ModelTest(unittest.TestCase):
    def test_show_visual_overlays_copies_of_the_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            first, second = root / "work" / "side-by-side.png", root / "list" / "side-by-side.png"
            gone = root / "gone" / "side-by-side.png"
            write(root, "work/side-by-side.png", "one")
            write(root, "list/side-by-side.png", "two")
            rows = [{"name": "work", "path": str(first), "exists": True},
                    {"name": "list", "path": str(second), "exists": True},
                    {"name": "gone", "path": str(gone), "exists": False}]
            for label, me, has, result, want in (("shown", "%1", True, True, True), ("refused", "%1", True, False, False),
                                                 ("no ME", "", True, True, True), ("no agterm", "%1", False, True, True)):
                with self.subTest(label), mock.patch.object(agterm, "ME", me), \
                        mock.patch.object(agterm, "has_agterm", return_value=has), \
                        mock.patch.object(agterm, "overlay", return_value=result) as overlay:
                    self.assertIs(agterm.show_visual("ws", rows), want)
                    if not (me and has):
                        overlay.assert_not_called()
                        continue
                    overlay.assert_called_once()
                    view, kind = overlay.call_args.args
                    self.addCleanup(shutil.rmtree, view.parent, True)
                    self.assertEqual((view.name, kind), ("visual.md", "markdown"))
                    self.assertEqual((view.parent / "1.png").read_text(), "one")
                    self.assertEqual((view.parent / "2.png").read_text(), "two")
                    text = view.read_text()
                    self.assertIn("(1.png)", text)
                    self.assertIn("(2.png)", text)
                    self.assertIn(str(gone), text)
                    self.assertNotIn(str(first), text)
                    self.assertFalse((view.parent / "3.png").exists())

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
                write_state(root / f"a/features/{st['feature']}", st)
                if usd is not None:
                    write(root, f"a/features/{st['feature']}/cost/x.json", json.dumps({"usd": usd}))
            write_state(root / "b/features/asks", state("asks", "todo"))
            calls = []

            def yq(path, expr):
                calls.append((pathlib.Path(path), expr))
                if pathlib.Path(path).parent.name != "a":
                    return ""  # what _yq gives on any error
                if "tracker" in expr:
                    return "github"
                if "github" in expr:
                    return "owner/a"
                return ""

            with mock.patch.object(board_model, "WORKSPACES", root), mock.patch.object(board_model, "_yq", yq):
                got = {w["name"]: w for w in board_model.load_workspaces()}

            self.assertEqual(set(got), {"a", "b"})
            a, b = got["a"], got["b"]
            self.assertEqual((a["dir"], a["tracker"], a["github_repo"], a["repo"]),
                             (root / "a", "github", "owner/a", "/src/a"))
            self.assertEqual([st["_github_repo"] for st in a["features"]], ["owner/a"] * len(a["features"]))
            self.assertTrue(a["features"], "the repo fallback needs a feature to attach to")
            self.assertEqual((b["tracker"], b["github_repo"], b["repo"]), ("none", "", "/src/b"))
            self.assertFalse([c for c in calls if c[1].startswith(".repo")], "the repo is not read through yq")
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

    def test_workspace_leader_text(self):
        import flowy_agents
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            write(root, "a/flowy.yaml", "repo: /x\nagents:\n  leader: {provider: claude, model: claude-opus-5-5}\n")
            write(root, "b/flowy.yaml", "repo: /x\n")
            write(root, "c/flowy.yaml", "repo: /x\n")
            with mock.patch.object(flowy_agents, "load_agents", autospec=True, return_value={}):
                self.assertEqual(board_model.leader_text(root / "a"), "claude/claude-opus-5-5")
                self.assertEqual(board_model.leader_text(root / "b"), "claude/claude-sonnet-5-5")
                with mock.patch.object(board_model, "_yq", return_value=""):
                    self.assertEqual(board_model.leader_text(root / "c"), "claude/claude-sonnet-5-5")

    def test_foreign_feature_reads_without_sessions(self):
        """A feature committed on another device (machine keys, no local file) reads as not taken over."""
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as home:
            root = pathlib.Path(tmp)
            write(root, "a/flowy.yaml", "repo: /src/a\n")
            raw = state("asks", "in-progress", needs=[{**need(1), "to": "SX:PX"}], tasks=["todo", "failed"])
            raw["orchestrator"] = {"session": "OS", "pane": "OP"}
            raw["orchestrator_since"] = "2026-01-01T00:00:00"
            for t in raw["tasks"].values():
                t.update(session="TS", worktree="/other/w")
            fdir = root / "a/features/asks"
            fdir.mkdir(parents=True)
            (fdir / "state.json").write_text(json.dumps(raw), encoding="utf-8")  # raw-state-ok
            plain = state("asks", "in-progress", needs=[need(1)], tasks=["todo", "failed"])
            write_state(root / "a/features/plain", dict(plain, feature="plain"))
            with mock.patch.dict(os.environ, {"HOME": home}), mock.patch.object(board_model, "WORKSPACES", root):
                feats = {st["feature"]: st for st in board_model.load_features(root / "a")}
            self.assertEqual(set(feats), {"asks", "plain"})
            st = feats["asks"]
            self.assertIsNone(board_model.orchestrator_session(st))
            item = {"st": st, "need": st["needs"][0], "task": None}
            self.assertIsNone(board_model.asker(item))
            self.assertIsNone(board_model.asker({"st": st, "need": None, "task": "2"}))
            self.assertEqual(board_model.workspace_counts([st]), board_model.workspace_counts([feats["plain"]]))

    def test_foreign_feature_shows_not_taken_over(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as home:
            root = pathlib.Path(tmp)
            write(root, "a/flowy.yaml", "repo: /src/a\n")
            with mock.patch.dict(os.environ, {"HOME": home}), mock.patch.object(board_model, "WORKSPACES", root):
                for name in ("mine", "theirs"):
                    write_state(root / "a/features" / name, state(name, "in-progress", tasks=["todo"]), home=home)
                (root / "a/features/theirs/state.local.json").unlink()
                self.assertTrue(flowy_statefile.is_foreign(root / "a/features/theirs"))
                self.assertFalse(flowy_statefile.is_foreign(root / "a/features/mine"))
                feats = {st["feature"]: st for st in board_model.load_features(root / "a")}
            self.assertEqual((feats["mine"].get("_foreign"), feats["theirs"].get("_foreign")), (False, True))
            self.assertEqual((board_model.foreign_label(feats["mine"]), board_model.foreign_label(feats["theirs"])),
                             ("", "not taken over"))

    def test_budget_line(self):
        def feature(stage, cost, budget=None):
            st = {**state("f", stage), "_cost": cost}
            return st if budget is None else {**st, "budget_usd": budget}

        features = [feature("in-progress", 5.0, 10), feature("todo", 7.0, 20), feature("released", 100.0, 500)]
        self.assertEqual(board_model.budget_line(features), "$12.00 of $30 across 2 open features")
        unbudgeted = [feature("in-progress", 5.0), feature("todo", 7.0), feature("closed", 100.0)]
        self.assertEqual(board_model.budget_line(unbudgeted), "$12.00 across 2 open features")

    def test_stage_sections(self):
        created = "2026-01-01T00:00:00Z"
        features = [
            state("shipped", "released"),
            state("odd-specs", "specs"),
            state("doing-old", "in-progress"),
            state("waiting", "todo"),
            state("dropped", "closed"),
            state("odd-empty", ""),
            {**state("doing-new", "in-progress"), "created": created},
            state("ready", "release-ready"),
            state("odd-unknown", "?"),
            {"feature": "odd-missing", "needs": [], "tasks": {}},
            {**state("odd-legacy", "planning"), "legacy": True},  # state.md only
            # an equal `created` in one section: by name
            {**state("tied-b", "release-ready"), "created": created},
            {**state("tied-a", "release-ready"), "created": created},
        ]
        sections = board_model.stage_sections(features)
        self.assertEqual([(stage, [st["feature"] for st in group]) for stage, group in sections], [
            ("todo", ["waiting"]),
            ("in-progress", ["doing-new", "doing-old"]),  # creation order: dated first
            ("release-ready", ["tied-a", "tied-b", "ready"]),
            ("other", ["odd-empty", "odd-legacy", "odd-missing", "odd-specs", "odd-unknown"]),
            ("released", ["shipped"]),
            ("closed", ["dropped"]),
        ])  # no planning or decomposition entry: empty sections are omitted
        self.assertEqual(board_model.stage_sections([]), [])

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

    def test_feature_timeline_steps(self):
        labels = ["To Do", "Planning", "Decomposition", "In progress", "Release Ready", "Released"]
        states = ["done", "done", "current", "todo", "todo", "todo"]
        got = board_model.feature_timeline({"stage": "decomposition"})
        self.assertEqual([tuple(c) for c in got], list(zip(labels, states)))

    def test_feature_timeline_off_list(self):
        labels = ["To Do", "Planning", "Decomposition", "In progress", "Release Ready", "Released"]
        states = ["done", "done", "done", "current", "todo", "todo"]
        for stage, label in (("closed", "Closed"), ("weird", "weird")):
            with self.subTest(stage=stage):
                got = board_model.feature_timeline({"stage": stage})
                self.assertEqual([tuple(c) for c in got], list(zip([*labels[:3], label, *labels[4:]], states)))
        with self.subTest(stage=None):
            got = board_model.feature_timeline({})
            self.assertEqual([tuple(c) for c in got], list(zip(labels, ["current"] + ["todo"] * 5)))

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

    def test_inbox_items_grouped(self):
        def ask(nid, since, **extra):
            return {"id": nid, "text": f"text {nid}", "task": None, "since": since, **extra}

        board = {"reply": "board", "to": "S1:left"}
        a = {**state("a", "in-progress", needs=[
            ask("q-late", "2026-01-05T00:00:00", answer="yes", delivery="sent", **board),
            ask("approve-plan", "2026-01-04T00:00:00", kind="plan-review", **board),
            ask("gone", "2026-01-01T00:00:00", task="2"),
        ]), "tasks": {"1": {"stage": "failed", "updated": "2026-01-03T00:00:00"},
                      "2": {"stage": "closed", "updated": "2026-01-01T00:00:00"},
                      "3": {"stage": "implementation", "updated": "2026-01-01T00:00:00"}}}
        b = {**state("b", "in-progress", needs=[
            ask("q-early", "2026-01-02T00:00:00", answer="no", delivery="failed", delivery_error="boom"),
            ask("approve-plan", "2026-01-06T00:00:00", reply="board", to="S2"),
        ]), "tasks": {"1": {"stage": "stalled", "updated": "2026-01-01T00:00:00"},
                      "2": {"stage": "blocked", "updated": "2026-01-07T00:00:00"}}}
        done = state("c", "released", needs=[ask("q", "2026-01-01T00:00:00")], tasks=["failed"])

        got = board_model.inbox_items([a, b, done])

        def ident(item):
            return item["kind"], item["feature"], item["need"]["id"] if item["need"] else item["task"]

        self.assertEqual([ident(i) for i in got], [
            ("plan-review", "a", "approve-plan"), ("plan-review", "b", "approve-plan"),
            ("question", "b", "q-early"), ("question", "a", "q-late"),
            ("failed", "b", "1"), ("failed", "a", "1"), ("failed", "b", "2")])
        by = {ident(i): i for i in got}
        self.assertEqual(by["question", "a", "q-late"]["marker"], "sent")
        self.assertEqual(by["question", "b", "q-early"]["marker"], "not delivered: boom")
        self.assertEqual(by["plan-review", "a", "approve-plan"]["marker"], "")
        self.assertTrue(by["question", "a", "q-late"]["answerable"])
        self.assertTrue(by["plan-review", "b", "approve-plan"]["answerable"])
        self.assertFalse(by["question", "b", "q-early"]["answerable"])
        self.assertIs(by["question", "a", "q-late"]["st"], a)
        self.assertEqual(by["failed", "a", "1"]["since"], "2026-01-03T00:00:00")
        # an approve-plan need that is not answered from the board is a plain question
        plain = state("d", "planning", needs=[ask("approve-plan", "2026-01-01T00:00:00")])
        self.assertEqual([i["kind"] for i in board_model.inbox_items([plain])], ["question"])
        self.assertEqual(board_model.inbox_items([]), [])
        # answered, but the delivery was never recorded: not shown as an unanswered question (AC-10)
        lost = state("e", "planning", needs=[ask("q", "2026-01-01T00:00:00", answer="yes", **board)])
        self.assertEqual(board_model.inbox_items([lost])[0]["marker"], "not delivered")
        # an answered planning need shows whether a session waits for it; a task need keeps "answered (polled)"
        with tempfile.TemporaryDirectory() as tmp:
            polled = {"reply": "board", "poll": True, "answered": "2026-01-02T00:00:00", "answer": "ok"}
            g = {**state("g", "planning", needs=[ask("approve-plan", "2026-01-01T00:00:00", **polled),
                                                 ask("tq-1-1", "2026-01-02T00:00:00", **polled)]),
                 "_ws": "alpha", "_dir": tmp}
            with mock.patch.object(flowy_waiters, "waiters", return_value=[]), \
                    mock.patch.object(flowy_waiters, "picked_up", return_value=False), \
                    mock.patch.object(agterm, "has_agterm", return_value=False):
                markers = {i["need"]["id"]: i["marker"] for i in board_model.inbox_items([g])}
        self.assertTrue(markers["approve-plan"].startswith("recorded, nobody is waiting:"), markers)
        self.assertEqual(markers["tq-1-1"], "answered (polled)")

    def test_webrev_runs_the_installed_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = pathlib.Path(tmp) / "skill"
            write(skill, "scripts/webrev.py", "#!/bin/sh\n")
            (skill / "scripts/webrev.py").chmod(0o755)
            done = mock.Mock(returncode=2, stdout="notes", stderr="")
            with mock.patch.dict(agterm.os.environ, {"FLOWY_ANNOTATE": str(skill), "HOME": tmp}), \
                    mock.patch.object(agterm.subprocess, "run", return_value=done) as run:
                self.assertEqual(agterm.webrev(pathlib.Path("/f/1_plan.md"), "Plan"), (2, "notes"))
            argv = run.call_args.args[0]
            output = argv[argv.index("--output") + 1]
            self.addCleanup(agterm.remove_tmpdir, str(pathlib.Path(output).parent))
            self.assertEqual(argv[:3], [str(skill / "scripts/webrev.py"), "review", "/f/1_plan.md"])
            self.assertEqual(pathlib.Path(output).name, "result")
            self.assertEqual(argv[argv.index("--title") + 1], "Plan")
            self.assertIsNone(run.call_args.kwargs.get("timeout"))
            self.assertFalse(run.call_args.kwargs.get("shell", False))

    def test_webrev_not_installed(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(agterm.os.environ, {"FLOWY_ANNOTATE": tmp, "HOME": tmp}), \
                mock.patch.object(agterm.subprocess, "run") as run:
            rc, out = agterm.webrev(pathlib.Path("/f/1_plan.md"), "Plan")
            run.assert_not_called()
            self.assertEqual(rc, 1)
            self.assertIn("annotate-document not installed", out)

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
            for cmd in ("need", "stage", "--help", ""):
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
        self.assertEqual(agterm.ALLOWED_STATE_CMDS, {"sync", "release", "close", "answer", "request", "orchestrator",
                                                     "request-done", "task", "attempt", "done", "cleanup",
                                                     "pause"})


if __name__ == "__main__":
    unittest.main()
