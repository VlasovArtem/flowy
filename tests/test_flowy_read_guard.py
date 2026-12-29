"""The Read hook `flowy-read-guard.py`: files over the line limit are refused, image files are not counted."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN


def load_guard():
    loader = importlib.machinery.SourceFileLoader("flowy_read_guard_under_test", str(BIN / "flowy-read-guard.py"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class ReadGuardTest(unittest.TestCase):
    def test_images_are_not_counted(self):
        guard = load_guard()
        tmp = tempfile.TemporaryDirectory(prefix="flowy-readguard-")
        self.addCleanup(tmp.cleanup)
        with mock.patch.object(guard, "guard_config", return_value=(300, ["sonnet"])), \
                mock.patch.object(guard, "model_of", return_value="claude-sonnet-5-5"):
            for name in ("a.png", "b.PNG", "c.jpg", "d.txt"):
                with self.subTest(name):
                    path = pathlib.Path(tmp.name) / name
                    path.write_bytes(b"\n" * 400)
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        guard.main({"cwd": tmp.name, "tool_input": {"file_path": str(path)}})
                    if name == "d.txt":
                        lines = out.getvalue().splitlines()
                        self.assertEqual(len(lines), 1, out.getvalue())
                        output = json.loads(lines[0])["hookSpecificOutput"]
                        self.assertEqual(output["permissionDecision"], "deny")
                        self.assertIn("has 400 lines", output["permissionDecisionReason"])
                    else:
                        self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
