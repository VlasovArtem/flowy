"""bin/flowy_engine.py: the engine of an existing feature and its tasks comes from state.json only (ADR 0082)."""
import os
import subprocess
import sys
import unittest
from unittest import mock

from tests.helpers import BIN, ROOT

sys.path.insert(0, str(BIN))
import flowy_config  # noqa: E402
import flowy_engine  # noqa: E402


class ResolverTest(unittest.TestCase):
    def test_engine_of_a_feature_and_its_tasks_comes_from_the_state(self):
        todo = {"stage": "todo"}
        started = {"stage": "implementation", "attempt": 1}
        cases = [  # name, state, feature engine, {task: engine}
            ("coordinator", {"engine": "coordinator", "tasks": {"1": {**todo, "runner": "tick"}, "2": todo,
                                                                "3": {**started, "runner": "model"}}},
             "coordinator", {"1": "coordinator", "2": "coordinator", "3": "coordinator"}),
            ("stored tick", {"engine": "tick", "tasks": {"1": todo, "2": started, "3": {**started, "runner": "model"},
                                                         "4": {**started, "runner": "tick"}}},
             "tick", {"1": "tick", "2": "model", "3": "model", "4": "tick"}),
            ("stored model", {"engine": "model", "tasks": {"1": {**todo, "runner": "tick"}, "2": todo}},
             "model", {"1": "tick", "2": "model"}),
            ("no engine", {"tasks": {"1": {**todo, "runner": "tick"}, "2": todo, "3": started}},
             "model", {"1": "tick", "2": "model", "3": "model"}),
            ("engine not a string", {"engine": ["tick"], "tasks": {"1": todo, "2": {**todo, "runner": "tick"}}},
             "model", {"1": "model", "2": "tick"}),
            ("engine a number", {"engine": 5, "tasks": {"1": todo}}, "model", {"1": "model"}),
            ("unknown string", {"engine": "fast", "tasks": {"1": todo}}, "model", {"1": "model"}),
        ]
        runners = {"coordinator": "model", "tick": "tick", "model": "model"}

        def check(name, state, feature, tasks):
            self.assertEqual(flowy_engine.feature_engine(state), feature, name)
            self.assertEqual(flowy_engine.runner_of(state), runners[feature], name)
            for n, want in tasks.items():
                self.assertEqual(flowy_engine.task_engine(state, n), want, f"{name} task {n}")

        for name, state, feature, tasks in cases:
            with self.subTest(name):
                check(name, state, feature, tasks)
        with self.subTest("the workspace default changes nothing"):
            key = flowy_config.KEYS["engine"]
            patched = {**flowy_config.KEYS, "engine": type(key)(key.type, key.allowed, "coordinator")}
            with mock.patch.object(flowy_config, "KEYS", patched):
                for name, state, feature, tasks in cases:
                    check(name, state, feature, tasks)


    def test_tick_refusal_names_the_engine_command_and_the_last_release(self):
        fdir = "/ws/features/demo"
        with_task = flowy_engine.tick_refusal(fdir, 3)
        without = flowy_engine.tick_refusal(fdir)
        for text in (with_task, without):
            self.assertEqual(len(text.splitlines()), 1, text)
            for needle in (f"flowy-state {fdir} engine coordinator", f"flowy {flowy_engine.LAST_TICK_RELEASE}", "close"):
                self.assertIn(needle, text)
        self.assertIn("task 3", with_task)
        self.assertNotIn("task 3", without)
        with self.subTest("no feature folder"):
            self.assertIn("flowy-state <F> engine coordinator", flowy_engine.tick_refusal(None))


class CliTest(unittest.TestCase):
    def test_flowy_tick_prints_the_refusal(self):
        env = {**os.environ, "FLOWY_HOME": str(ROOT)}
        done = subprocess.run(["bash", str(BIN / "flowy"), "tick", "demo"], env=env, capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("engine coordinator", done.stderr)
        self.assertIn(f"flowy {flowy_engine.LAST_TICK_RELEASE}", done.stderr)
