"""tests.state_inproc: what run_state leaves in the process, and what the script's main() can import."""
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from tests import state_inproc
from tests.helpers import BIN


class RunStateImportsTest(unittest.TestCase):
    def run_fake_main(self, main):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(state_inproc, "load_script", return_value=types.SimpleNamespace(
                    main=main, subprocess=subprocess, flowy_schedule_inputs=types.SimpleNamespace(IN_PROCESS=False))):
            return state_inproc.run_state(d, "x")

    def test_lazy_imports_in_main_find_the_bin_modules_and_the_path_is_restored(self):
        seen = {}

        def main():
            for name in ("flowy_inbox", "flowy_step"):
                sys.modules.pop(name, None)  # as in a fresh process: nothing imported yet
            import flowy_inbox, flowy_step  # noqa: E401
            seen["ok"] = bool(flowy_inbox and flowy_step)

        with mock.patch.object(sys, "path", [p for p in sys.path if p != str(BIN)]):
            before = list(sys.path)
            self.run_fake_main(main)
            self.assertEqual(sys.path, before)
        self.assertTrue(seen.get("ok"))

    def test_load_script_leaves_sys_path_unchanged(self):
        before = list(sys.path)
        state_inproc.load_script()
        self.assertEqual(sys.path, before)
