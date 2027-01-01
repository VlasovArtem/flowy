"""bin/flowy_engine.py: the engine of an existing feature and its tasks comes from state.json only (ADR 0080)."""
import sys
import unittest
from unittest import mock

from tests.helpers import BIN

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
