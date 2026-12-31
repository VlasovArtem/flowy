"""Unit tests for tui/board_links.py (stdlib-only, no Textual required)."""
import ast
import importlib.util
import re
import subprocess
import unittest
from types import SimpleNamespace
from unittest import mock

from tests import test_board_screens as screens
from tests.board_case import BoardCase
from tests.helpers import ROOT

BOARD_LINKS_PATH = ROOT / "tui" / "board_links.py"


def load_board_links():
    spec = importlib.util.spec_from_file_location("board_links", BOARD_LINKS_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_call(node):
    """The name of the file-changing operation `node` is, or None."""
    if isinstance(node, ast.Attribute):
        dotted = f"{node.value.id}.{node.attr}" if isinstance(node.value, ast.Name) else node.attr
        if dotted in ("os.replace", "shutil.rmtree") or node.attr == "write_text":
            return dotted
    if isinstance(node, ast.ImportFrom) and node.module in ("os", "shutil"):
        return next((a.name for a in node.names if a.name in ("replace", "rmtree")), None)
    if isinstance(node, ast.Call):
        func = node.func
        if getattr(func, "id", getattr(func, "attr", None)) == "open":
            for arg in [*node.args, *(k.value for k in node.keywords if k.arg == "mode")]:
                value = getattr(arg, "value", None)
                if isinstance(value, str) and re.fullmatch(r"[rwaxbt+]+", value) and set(value) & set("wa"):
                    return "open"
    return None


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

    def test_link_only_https(self):
        link = self.bl._link
        for url, text in (("file:///etc/passwd", "x"), ("javascript:x", "y"), ("http://example.com", "z"),
                          ("HTTPS.evil://x", "w"), (None, "n")):
            with self.subTest(url=url):
                self.assertEqual(link(url, text), text)
                self.assertEqual(link(url, "[b]"), "\\[b]")
        url = "https://github.com/o/r/pull/1"
        self.assertEqual(link(url, "[b]"), f"[link={url}]\\[b][/link]")
        self.assertEqual(self.bl.task_cell({"branch": "[red]x"}, "o/r"), "\\[red]x")

    def test_board_stays_read_only(self):
        links_src = BOARD_LINKS_PATH.read_text(encoding="utf-8")
        self.assertNotIn("write_text", links_src, "tui/board_links.py must not write files")
        self.assertNotIn("state.json", links_src, "tui/board_links.py must not touch state.json")
        agterm_tree = ast.parse((ROOT / "tui" / "agterm.py").read_text(encoding="utf-8"))
        allowed = next(ast.literal_eval(n.value) for n in agterm_tree.body
                       if isinstance(n, ast.Assign) and n.targets[0].id == "ALLOWED_STATE_CMDS")
        self.assertEqual(allowed, {"sync", "release", "close", "answer", "request", "orchestrator", "request-done",
                                   "task", "attempt", "done", "cleanup", "claim-next", "pause"})
        paths = sorted((ROOT / "tui").rglob("*.py"))
        self.assertLessEqual({"agterm.py", "board.py", "board_model.py", "board_links.py", "board_sync.py"},
                             {p.name for p in paths})
        writes = []
        for path in paths:
            name = path.relative_to(ROOT).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"))
            # docstrings and other bare strings may mention anything
            prose = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
            for node in ast.walk(tree):
                where = f"{name}:{getattr(node, 'lineno', 0)}"
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
                    if name != "tui/board_sync.py":
                        self.assertNotEqual(node.value, "gh", f"{where}: only tui/board_sync.py runs gh")
                    if name != "tui/agterm.py":
                        self.assertNotIn("flowy-state", node.value, f"{where}: only tui/agterm.py runs flowy-state")
                if name == "tui/headless.py":  # only the pid write_text and the coordinator.log append open
                    writes.extend(w for w in [_write_call(node)] if w)
                elif name != "tui/agterm.py":
                    self.assertIsNone(_write_call(node), f"{where}: only tui/agterm.py may write")
        self.assertEqual(sorted(writes), ["open", "write_text"], "headless.py: one pid write, one log open")

    def test_open_url_no_link_noop(self):
        self.assertIsNone(self.bl.primary_url("feature", {}))
        self.assertIsNone(self.bl.primary_url("feature", {"issue": 54, "github_repo": "bad repo"}))
        self.assertIsNone(self.bl.primary_url("task", {"github_repo": "VlasovArtem/flowy"}, {}))
        self.assertIsNone(self.bl.primary_url("task", {"github_repo": "bad repo"}, {"pr": 60, "issue": 55}))

        popen = mock.Mock()
        self.assertFalse(self.bl.open_url(None, platform="darwin", popen=popen))
        self.assertFalse(self.bl.open_url("", platform="darwin", popen=popen))
        popen.assert_not_called()

    @unittest.skipIf(screens.board is None, "textual is not installed")
    def test_feature_row_ai_tag(self):
        from screens.workspace import WorkspaceScreen
        screen = SimpleNamespace(app=SimpleNamespace(live={}, live_complete=True))
        for name, approval, tagged in (("model", {"approver": "claude-opus-5-5"}, True),
                                       ("developer", {"approver": "developer"}, False), ("none", None, False)):
            with self.subTest(name):
                st = {"feature": "f", "ticket": "#12", "title": "Zeta title", "stage": "in-progress", "tasks": {},
                      "needs": [], "_cost": 0}
                if approval:
                    st["plan_approval"] = approval
                label = WorkspaceScreen.feature_row(screen, st)[1]
                if tagged:
                    self.assertIn("AI", label)
                    self.assertLess(label.index("#12"), label.index("AI"))
                    self.assertLess(label.index("AI"), label.index("Zeta title"))
                else:
                    self.assertNotIn("AI", label)


@unittest.skipIf(screens.board is None, "textual is not installed")
class BoardLinkRenderingTest(BoardCase):
    async def test_feature_row_link(self):
        spec = {"alpha": {"linked": {"issue": 54, "github_repo": "owner/repo"},
                          "bad": {"issue": 55, "github_repo": "bad repo"}}}
        with screens.workspaces(spec):
            async with screens.board.Board().run_test() as pilot:
                await screens.settle(pilot)
                await pilot.press("enter")
                await screens.settle(pilot)
                linked = screens.cell(pilot.app, "f:linked", screens.LINK)
                self.assertEqual(linked.plain, "#54")
                self.assertIn("https://github.com/owner/repo/issues/54", " ".join(str(s.style) for s in linked.spans))
                plain = screens.cell(pilot.app, "f:bad", screens.LINK)
                self.assertEqual(plain.plain, "#55")
                self.assertNotIn("https://", " ".join(str(s.style) for s in plain.spans))


if __name__ == "__main__":
    unittest.main()
