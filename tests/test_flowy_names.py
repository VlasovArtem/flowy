"""bin/flowy_names.py: the name of a planner or orchestrator session, and the rename of the current one."""
import subprocess
import sys
import unittest

from tests.helpers import BIN, ROOT

sys.path.insert(0, str(BIN))
import flowy_names  # noqa: E402


class SessionNameTest(unittest.TestCase):
    def test_session_name(self):
        self.assertEqual(flowy_names.ROLES, ("planner", "orchestrator"))
        self.assertEqual(flowy_names.session_name("877_x", "planner"), "877_x#planner")
        self.assertEqual(flowy_names.session_name("877_x", "planner.r1"), "877_x#planner.r1")
        self.assertEqual(flowy_names.session_name("a/b c'$x", "orchestrator"), "a-b c--x#orchestrator")

    def test_rename_current(self):
        calls = []

        def fake(argv, **kw):
            calls.append((argv, kw))
            return subprocess.CompletedProcess(argv, fake.rc, "", "")
        fake.rc = 0

        self.assertFalse(flowy_names.rename_current("f#planner", env={}, run=fake))
        self.assertEqual(calls, [])
        env = {"AGTERM_SESSION_ID": "S1"}
        self.assertTrue(flowy_names.rename_current("f#planner", env=env, run=fake))
        argv, kw = calls[-1]
        self.assertEqual(argv, ["agtermctl", "session", "rename", "f#planner", "--target", "S1"])
        self.assertTrue(kw.get("capture_output") and kw.get("text"))
        self.assertEqual(kw.get("timeout"), 10)
        env = {"AGTERM_SESSION_ID": "S1", "AGTERM_WINDOW_ID": "W2", "AGTERM_SOCKET": "/s/sock"}
        self.assertTrue(flowy_names.rename_current("f#planner", env=env, run=fake))
        argv = calls[-1][0]
        self.assertEqual(argv[:6], ["agtermctl", "session", "rename", "f#planner", "--target", "S1"])
        self.assertEqual(argv[6:], ["--window", "W2", "--socket", "/s/sock"])
        n = len(calls)
        for marker in ("1", ""):
            env = {"AGTERM_SESSION_ID": "S1", "FLOWY_AUTOMATION_RUN": marker}
            self.assertFalse(flowy_names.rename_current("f#planner", env=env, run=fake))
        self.assertEqual(len(calls), n)

        def badbytes(argv, **kw):
            self.assertEqual(kw.get("errors"), "replace")
            return fake(argv, **kw)
        self.assertTrue(flowy_names.rename_current("f#planner", env={"AGTERM_SESSION_ID": "S1"}, run=badbytes))

        def boom(argv, **kw):
            raise OSError("no agtermctl")
        self.assertFalse(flowy_names.rename_current("f#planner", env={"AGTERM_SESSION_ID": "S1"}, run=boom))
        fake.rc = 1
        self.assertFalse(flowy_names.rename_current("f#planner", env={"AGTERM_SESSION_ID": "S1"}, run=fake))


class SkillCommandsTest(unittest.TestCase):
    def read(self, name):
        return (ROOT / "skills" / "flowy-feature" / name).read_text(encoding="utf-8")

    def test_session_commands(self):
        skill = self.read("SKILL.md")
        self.assertIn('--name "<feature>#orchestrator"', skill)
        self.assertIn('--name "<feature>#planner"', skill)
        self.assertIn("orchestrator --role planner", self.read("planning.md"))
        self.assertIn("orchestrator --role orchestrator", self.read("running.md"))
