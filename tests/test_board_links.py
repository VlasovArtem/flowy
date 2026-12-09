"""Unit tests for tui/board_links.py (stdlib-only, no Textual required)."""
import ast
import importlib.util
import subprocess
import unittest
from unittest import mock

from tests.helpers import ROOT

BOARD_LINKS_PATH = ROOT / "tui" / "board_links.py"
BOARD_PATH = ROOT / "tui" / "board.py"


def load_board_links():
    spec = importlib.util.spec_from_file_location("board_links", BOARD_LINKS_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class BoardLinksTest(unittest.TestCase):
    def setUp(self):
        self.bl = load_board_links()

    def test_repo_ok_and_urls(self):
        self.assertTrue(self.bl.repo_ok("VlasovArtem/flowy"))
        self.assertTrue(self.bl.repo_ok("a.b_c-1/x.y_z-2"))
        for bad in ("", "bad repo", "onlyowner", "a/b/c", None, 123):
            self.assertFalse(self.bl.repo_ok(bad), f"expected False for {bad!r}")

        self.assertEqual(
            self.bl.issue_url("VlasovArtem/flowy", 54),
            "https://github.com/VlasovArtem/flowy/issues/54",
        )
        self.assertEqual(
            self.bl.pr_url("VlasovArtem/flowy", 54),
            "https://github.com/VlasovArtem/flowy/pull/54",
        )
        for bad_repo in ("", "bad repo", None):
            self.assertIsNone(self.bl.issue_url(bad_repo, 54))
            self.assertIsNone(self.bl.pr_url(bad_repo, 54))
        for bad_num in (0, -1, None, "abc"):
            self.assertIsNone(self.bl.issue_url("VlasovArtem/flowy", bad_num))
            self.assertIsNone(self.bl.pr_url("VlasovArtem/flowy", bad_num))

    def test_feature_cell(self):
        self.assertEqual(
            self.bl.feature_cell({"issue": 54, "github_repo": "VlasovArtem/flowy"}),
            "[link=https://github.com/VlasovArtem/flowy/issues/54]#54[/link]",
        )
        self.assertEqual(self.bl.feature_cell({"issue": 54}), "#54")
        self.assertEqual(
            self.bl.feature_cell({"issue": 54, "github_repo": "bad repo"}),
            "#54",
        )
        self.assertEqual(
            self.bl.feature_cell({"github_repo": "VlasovArtem/flowy"}),
            "",
        )
        self.assertEqual(
            self.bl.feature_cell({"issue": None, "github_repo": "VlasovArtem/flowy"}),
            "",
        )

    def test_task_cell(self):
        repo = "VlasovArtem/flowy"
        self.assertEqual(
            self.bl.task_cell({"pr": 60, "issue": 55}, repo),
            "[link=https://github.com/VlasovArtem/flowy/pull/60]PR #60[/link] "
            "[link=https://github.com/VlasovArtem/flowy/issues/55]#55[/link]",
        )
        self.assertEqual(
            self.bl.task_cell({"pr": 60}, repo),
            "[link=https://github.com/VlasovArtem/flowy/pull/60]#60[/link]",
        )
        self.assertEqual(
            self.bl.task_cell({"issue": 55}, repo),
            "[link=https://github.com/VlasovArtem/flowy/issues/55]#55[/link]",
        )
        for bad_repo in (None, "", "bad repo"):
            self.assertEqual(self.bl.task_cell({"pr": 60, "issue": 55}, bad_repo), "PR #60 #55")
            self.assertEqual(self.bl.task_cell({"pr": 60}, bad_repo), "#60")
            self.assertEqual(self.bl.task_cell({"issue": 55}, bad_repo), "#55")
        self.assertEqual(self.bl.task_cell({"branch": "feature/x"}, repo), "feature/x")
        self.assertEqual(self.bl.task_cell({}, repo), "-")

    def test_detail_links_and_open_url(self):
        repo = "VlasovArtem/flowy"
        feat = {"issue": 54, "github_repo": repo}
        task = {"issue": 55, "pr": 60}

        f_lines = self.bl.detail_links("feature", feat)
        self.assertTrue(any("https://github.com/VlasovArtem/flowy/issues/54" in ln for ln in f_lines))

        f_plain = self.bl.detail_links("feature", {"issue": 54})
        self.assertTrue(any("#54" in ln and "[link=" not in ln for ln in f_plain))

        t_lines = self.bl.detail_links("task", feat, task)
        joined = "\n".join(t_lines)
        self.assertIn("https://github.com/VlasovArtem/flowy/issues/55", joined)
        self.assertIn("https://github.com/VlasovArtem/flowy/pull/60", joined)

        self.assertEqual(
            self.bl.primary_url("feature", feat),
            "https://github.com/VlasovArtem/flowy/issues/54",
        )
        self.assertEqual(
            self.bl.primary_url("task", feat, task),
            "https://github.com/VlasovArtem/flowy/pull/60",
        )
        self.assertEqual(
            self.bl.primary_url("task", feat, {"issue": 55}),
            "https://github.com/VlasovArtem/flowy/issues/55",
        )

        url = "https://github.com/VlasovArtem/flowy/pull/60"
        popen = mock.Mock()
        self.assertTrue(self.bl.open_url(url, platform="darwin", popen=popen))
        popen.assert_called_once_with(
            ["open", url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        popen.reset_mock()
        self.assertTrue(self.bl.open_url(url, platform="linux", popen=popen))
        popen.assert_called_once_with(
            ["xdg-open", url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        popen.reset_mock()
        self.assertFalse(self.bl.open_url(url, platform="win32", popen=popen))
        popen.assert_not_called()

        failing_popen = mock.Mock(side_effect=OSError("missing opener"))
        self.assertFalse(self.bl.open_url(url, platform="darwin", popen=failing_popen))

    def test_board_stays_read_only(self):
        links_src = BOARD_LINKS_PATH.read_text(encoding="utf-8")
        board_src = BOARD_PATH.read_text(encoding="utf-8")
        self.assertNotIn("write_text", links_src, "tui/board_links.py must not write files")
        self.assertNotIn("state.json", links_src, "tui/board_links.py must not touch state.json")
        for name, src in (("tui/board_links.py", links_src), ("tui/board.py", board_src)):
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                            self.assertNotEqual(sub.value, "gh", f"{name} must not invoke gh")
                            self.assertNotIn("flowy-state", sub.value, f"{name} must not invoke flowy-state")
            self.assertNotIn("os.replace", src, f"{name} must not atomically write state.json")

    def test_open_url_no_link_noop(self):
        self.assertIsNone(self.bl.primary_url("feature", {}))
        self.assertIsNone(self.bl.primary_url("feature", {"issue": 54, "github_repo": "bad repo"}))
        self.assertIsNone(self.bl.primary_url("task", {"github_repo": "VlasovArtem/flowy"}, {}))
        self.assertIsNone(self.bl.primary_url("task", {"github_repo": "bad repo"}, {"pr": 60, "issue": 55}))

        popen = mock.Mock()
        self.assertFalse(self.bl.open_url(None, platform="darwin", popen=popen))
        self.assertFalse(self.bl.open_url("", platform="darwin", popen=popen))
        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
