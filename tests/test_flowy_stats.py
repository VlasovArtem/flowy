"""bin/flowy-stats: features, cost by type, disk and RAM of one workspace (AC-13)."""
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

from tests.helpers import BIN, run_env, write

_loader = SourceFileLoader("flowy_stats", str(BIN / "flowy-stats"))
stats = importlib.util.module_from_spec(importlib.util.spec_from_loader("flowy_stats", _loader))
_loader.exec_module(stats)

AGENT_VARS = ("CLAUDECODE", "CODEX_SANDBOX", "CODEX_THREAD_ID", "FLOWY_AGENT_SESSION")
TYPES = ("feature", "fix", "bugfix", "unknown")


def size_of(folder):
    return sum(p.lstat().st_size for p in pathlib.Path(folder).rglob("*") if p.is_symlink() or not p.is_dir())


def fake_ps(result):
    """subprocess.run that answers `ps` with `result` (text or an exception) and runs everything else."""
    real = subprocess.run

    def run(argv, *args, **kwargs):
        if pathlib.Path(argv[0]).name != "ps":
            return real(argv, *args, **kwargs)
        if isinstance(result, BaseException):
            raise result
        out = result if kwargs.get("text") else result.encode()
        return subprocess.CompletedProcess(argv, 0, out, "" if kwargs.get("text") else b"")

    return mock.patch.object(stats.subprocess, "run", run)


class StatsCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        self.ws = self.root / "ws"
        self.repo = self.root / "repo"
        self.repo.mkdir()
        write(self.ws, "flowy.yaml", f"repo: {self.repo}\n")

    def feature(self, name, kind=None, costs=(), tasks=None):
        fdir = self.ws / "features" / name
        write(fdir, "state.json", json.dumps({"feature": name, "stage": "todo", "tasks": tasks or {}, "needs": []}))
        if kind is not None:
            write(fdir, "1_plan.md", f"---\nfeature: {name}\ntype: {kind}\n---\n\n# {name}\n")
        for i, usd in enumerate(costs):
            write(fdir, f"tasks/{i + 1}/cost/s{i}.json", json.dumps({"usd": usd}))
        return fdir

    def cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = stats.main(["--ws-dir", str(self.ws), *args])
        return code, out.getvalue()


class StatsTest(StatsCase):
    def test_stats_cost_by_type_disk_ram(self):
        self.feature("a", "feature", (1.0, 2.0),
                     {"1": {"stage": "merged", "cleanup": {"status": "done"}},
                      "2": {"stage": "merged", "cleanup": {"status": "blocked"}}, "3": {"stage": "todo"}})
        self.feature("b", "feature")
        self.feature("c", "fix", (4.0,), {"1": {"stage": "merged", "cleanup": {"status": "pending"}}})
        self.feature("d", None, (0.5,), {"1": {"stage": "merged", "cleanup": {"status": "off"}}})
        self.feature("e", "chore")
        self.feature("f", "fix", (2.0,))
        older = self.ws / "features" / "old"  # only state.md: counted with its tasks/ folders
        write(older, "state.md", "# old\n")
        write(older, "tasks/1/cost/s0.json", json.dumps({"usd": 1.0}))
        worktrees = self.root / ".worktrees"
        write(worktrees, "ws-a-1/file", "x" * 100)
        write(worktrees, "ws-a-1/sub/file", "x" * 50)
        write(worktrees, "ws-c-1/file", "x" * 7)
        write(worktrees, "ws-zz-a-1/file", "x" * 999)  # another workspace: ws-zz
        write(worktrees, "ws-gone-1/file", "x" * 999)  # no such feature
        os.symlink(self.repo, worktrees / "ws-a-1" / "link")
        write(self.repo, "big", "x" * 5000)  # behind the symlink: never counted

        ps = ("  100  10 python3\n    1  20 claude\n    2  30 /opt/x y/codex\n    3  40 agy\n"
              "    4  50 claude\n    5  60 vim\n    6  70 claude\n")
        cwds = [(100, str(self.ws)), (1, str(self.ws / "features" / "a")), (2, str(self.repo / "src")),
                (3, str(worktrees / "ws-a-1")), (4, str(self.root / "elsewhere")), (5, str(self.repo)),
                (6, str(worktrees / "ws-zz-a-1"))]
        with fake_ps(ps), mock.patch.object(stats, "process_cwds", return_value=cwds):
            code, out = self.cli("--json", "--board-pid", "100")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual((data["features"], data["tasks"]), (7, 6))
        self.assertEqual(data["by_type"], {
            "feature": {"features": 2, "with_cost": 1, "total_usd": 3.0, "avg_usd": 3.0},
            "fix": {"features": 2, "with_cost": 2, "total_usd": 6.0, "avg_usd": 3.0},
            "bugfix": {"features": 0, "with_cost": 0, "total_usd": 0, "avg_usd": None},
            "unknown": {"features": 3, "with_cost": 2, "total_usd": 1.5, "avg_usd": 0.75}})
        expected = sum(size_of(worktrees / n) for n in ("ws-a-1", "ws-c-1"))
        self.assertEqual(data["disk"], {"worktrees_bytes": expected, "features_bytes": size_of(self.ws / "features")})
        self.assertEqual(data["ram"], {"board_bytes": 10 * 1024, "agents_bytes": 90 * 1024, "agent_processes": 3})
        self.assertEqual(data["cleanup"], {"off": 1, "pending": 1, "done": 1, "blocked": 1})

    def test_stats_empty_workspace(self):
        env = {k: v for k, v in os.environ.items() if k not in AGENT_VARS}
        code, out, err = run_env("flowy-stats", "--ws-dir", str(self.ws), "--json", cwd=self.root, env=env)
        self.assertEqual(code, 0, err)
        data = json.loads("\n".join(out))
        self.assertEqual((data["features"], data["tasks"]), (0, 0))
        self.assertEqual(sorted(data["by_type"]), sorted(TYPES))
        for kind in TYPES:
            self.assertEqual(data["by_type"][kind], {"features": 0, "with_cost": 0, "total_usd": 0, "avg_usd": None})
        self.assertEqual(data["disk"], {"worktrees_bytes": 0, "features_bytes": 0})
        self.assertIsNone(data["ram"]["board_bytes"])  # no --board-pid
        self.assertEqual(data["cleanup"], {"off": 0, "pending": 0, "done": 0, "blocked": 0})

    def test_stats_missing_workspace_fails(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = stats.main(["--ws-dir", str(self.root / "nope"), "--json"])
        self.assertNotEqual(code, 0)
        self.assertIn("nope", err.getvalue())

    @unittest.skipIf(os.geteuid() == 0, "root reads every folder")
    def test_stats_unreadable_value_unknown(self):
        fdir = self.feature("a", "feature", tasks={"1": {"stage": "todo"}})
        for locked in (fdir / "locked", self.root / ".worktrees" / "ws-a-1" / "locked"):
            locked.mkdir(parents=True)
            locked.chmod(0)
            self.addCleanup(locked.chmod, 0o755)
        with fake_ps(OSError("no ps")), mock.patch.object(stats, "process_cwds", return_value=[]):
            code, out = self.cli("--json", "--board-pid", "100")
            text_code, text = self.cli("--board-pid", "100")
        self.assertEqual((code, text_code), (0, 0))
        data = json.loads(out)
        self.assertEqual(data["disk"], {"worktrees_bytes": None, "features_bytes": None})
        self.assertEqual(data["ram"], {"board_bytes": None, "agents_bytes": None, "agent_processes": None})
        self.assertEqual(data["features"], 1)
        for line in ("worktrees: unknown", "feature folders: unknown", "board: unknown",
                     "agents: unknown in unknown processes"):
            self.assertIn(line, text)

        with fake_ps("  100  10 python3\n"), mock.patch.object(stats, "process_cwds", return_value=None):
            code, out = self.cli("--json", "--board-pid", "100")
        self.assertEqual(json.loads(out)["ram"],
                         {"board_bytes": 10 * 1024, "agents_bytes": None, "agent_processes": None})

    def collect(self, ps="  100  10 python3\n    1  20 claude\n", cwds=None):
        cwds = [(1, str(self.ws))] if cwds is None else cwds
        with fake_ps(ps), mock.patch.object(stats, "process_cwds", return_value=cwds):
            return stats.collect(self.ws, 100)

    def test_stats_unreadable_state_leaves_worktrees_unknown(self):
        fdir = self.feature("a", "feature", tasks={"1": {"stage": "todo"}})
        write(fdir, "state.json", "{")
        data = self.collect()
        self.assertEqual((data["tasks"], data["disk"]["worktrees_bytes"]), (None, None))
        self.assertEqual((data["ram"]["agents_bytes"], data["ram"]["agent_processes"]), (None, None))
        self.assertEqual(data["ram"]["board_bytes"], 10 * 1024)

    def test_stats_unreadable_task_plan_keeps_counts(self):
        fdir = self.feature("a", "feature", tasks={"1": {"stage": "todo", "cleanup": {"status": "done"}}})
        (fdir / "tasks" / "1" / "0_plan.md").mkdir(parents=True)  # not readable as a file
        data = self.collect()
        self.assertEqual((data["tasks"], data["cleanup"]["done"]), (1, 1))
        self.assertIsNone(data["disk"]["worktrees_bytes"])
        self.assertEqual((data["ram"]["agents_bytes"], data["ram"]["agent_processes"]), (None, None))

    def test_stats_unreadable_cost_unknown(self):
        self.feature("good", "feature", (4.0,))
        self.feature("fix", "fix", (1.0,))
        for bad in ("{", "[1]", '{"usd": "x"}'):
            with self.subTest(bad=bad):
                write(self.feature("bad", "feature", (1.0,)), "tasks/2/cost/s.json", bad)
                data = self.collect()
                self.assertEqual(data["by_type"]["feature"],
                                 {"features": 2, "with_cost": 2, "total_usd": None, "avg_usd": None})
                self.assertEqual(data["by_type"]["fix"]["total_usd"], 1.0)
                self.assertIn("total unknown, average unknown", stats.stats_text(data))

    def test_stats_unreadable_repo_leaves_agents_unknown(self):
        write(self.ws, "flowy.yaml", "repo: [\n")
        ram = self.collect()["ram"]
        self.assertEqual(ram, {"board_bytes": 10 * 1024, "agents_bytes": None, "agent_processes": None})

    def test_stats_agent_with_a_process_title(self):
        ram = self.collect("    1  20 claude bg-spare\n    2  30 Claude Helper\n",
                           [(1, str(self.ws)), (2, str(self.ws))])["ram"]
        self.assertEqual((ram["agents_bytes"], ram["agent_processes"]), (20 * 1024, 1))

    @unittest.skipIf(os.geteuid() == 0, "root reads every folder")
    def test_stats_unsearchable_folders_unknown(self):
        self.feature("a", "feature", tasks={"1": {"stage": "todo"}})
        worktrees = self.root / ".worktrees"
        worktrees.mkdir()
        worktrees.chmod(0)
        self.addCleanup(worktrees.chmod, 0o755)
        self.assertIsNone(self.collect()["disk"]["worktrees_bytes"])
        locked = self.ws / "features" / "a"
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        data = self.collect()
        self.assertEqual((data["features"], data["tasks"], data["ram"]["agent_processes"]), (None, None, None))

    def test_stats_file_deleted_during_walk(self):
        folder = self.root / "tree"
        write(folder, "kept", "x" * 5)
        write(folder, "gone", "x" * 9)
        write(folder, "sub/file", "x" * 9)
        real = os.lstat

        def lstat(path, *args, **kwargs):
            if os.path.basename(path) == "gone":
                raise FileNotFoundError(path)
            return real(path, *args, **kwargs)

        with mock.patch.object(stats.os, "lstat", lstat):
            self.assertEqual(stats._size(folder), 14)
        real_walk = os.walk

        def walk(top, onerror=None, **kwargs):
            yield from real_walk(top, onerror=onerror, **kwargs)
            onerror(FileNotFoundError("a folder removed before it was walked"))

        with mock.patch.object(stats.os, "walk", walk):
            self.assertEqual(stats._size(folder), 23)

    def test_stats_writes_no_bytecode_for_its_imports(self):
        source = (BIN / "flowy-stats").read_text(encoding="utf-8")
        self.assertLess(source.index("sys.dont_write_bytecode = True"), source.index("from flowy_cleanup import"))


if __name__ == "__main__":
    unittest.main()
