"""bin/flowy_store.py: load and durable save of state.json."""
import contextlib
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from tests.helpers import BIN, register_workspace
from tests.state_helper import read_local, read_shared, read_state, write_state

sys.path.insert(0, str(BIN))
import flowy_config  # noqa: E402
import flowy_statefile  # noqa: E402
import flowy_store  # noqa: E402

ROOT = BIN.parent
_PARSE = ("json.load(", "json.loads(", "open(")


def _split_top(text):
    parts, depth, cur = [], 0, ""
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    return parts + [cur]


def _bound_names(text):
    """Names assigned from an expression that ends in "state.json" (also by position in a tuple assignment)."""
    names = set()
    for line in text.splitlines():
        m = re.match(r"^\s*([\w\s,]+?)\s*=(?!=)\s*(.+?)\s*(#.*)?$", line)
        if not m:
            continue
        left = [n.strip() for n in m.group(1).split(",")]
        right = _split_top(m.group(2))
        if len(left) == len(right):
            pairs = zip(left, right)
        else:
            pairs = [(left[0], m.group(2))] if len(left) == 1 else []
        for name, expr in pairs:
            if re.search(r"[\"']state(\.local)?\.json[\"']\s*\)*\s*$", expr.strip()) and name.isidentifier():
                names.add(name)
    return names


_ACCESS = ("json.load(", "json.loads(", "open(", ".read_text(", ".write_text(", "replace(", ".with_suffix(",
           "write_durable(")
_NAMES = ("state.json", "state.local.json")


def direct_reads(files):
    """`name:line: text` of each line that reads or writes state.json or state.local.json itself; `files` maps a
    repo-relative name to its text. A plain mention (a constant, a docstring, a .gitignore line) is not flagged."""
    found = []
    for name, text in files.items():
        bound = _bound_names(text)
        for no, line in enumerate(text.splitlines(), 1):
            if "statefile-ok" in line:
                continue
            bad = any(n in line for n in _NAMES) and any(p in line for p in _ACCESS)
            for n in bound:
                if re.search(r"json\.loads?\(\s*" + re.escape(n) + r"\.read_text", line) or re.search(
                        r"(open|write_durable|replace)\(\s*" + re.escape(n) + r"\b", line) or re.search(
                        r"\b" + re.escape(n) + r"\.(read_text|write_text|with_suffix)\(", line):
                    bad = True
            if bad:
                found.append(f"{name}:{no}: {line.strip()}")
    return found


def _tree_files():
    files = {}
    for top in ("bin", "tui"):
        for path in sorted((ROOT / top).rglob("*")):
            rel = path.relative_to(ROOT).as_posix()
            if (not path.is_file() or "__pycache__" in path.parts or path.suffix in (".pyc", ".png", ".json")
                    or rel == "bin/flowy_statefile.py"):
                continue
            try:
                files[rel] = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
    return files


class FailAt(flowy_store.FileOps):
    def __init__(self, step):
        self.step, self.calls = step, []

    def _do(self, step, real, *a):
        self.calls.append(step)
        if step == self.step:
            raise OSError(f"{step} failed")
        return real(*a)

    def fsync_file(self, fd):
        return self._do("fsync_file", super().fsync_file, fd)

    def replace(self, src, dst):
        return self._do("replace", super().replace, src, dst)

    def fsync_dir(self, folder):
        return self._do("fsync_dir", super().fsync_dir, folder)


class StoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name) / "f"
        self.dir.mkdir()
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        env = mock.patch.dict(os.environ, {"HOME": self._home.name})
        env.start()
        self.addCleanup(env.stop)

    def test_load_missing_is_none(self):
        self.assertIsNone(flowy_store.load(self.dir))

    def test_save_then_load(self):
        data = {"a": 1, "t": "ü", "orchestrator": {"session": "S"}, "tasks": {"1": {"stage": "todo", "session": "X"}}}
        flowy_store.save(self.dir, data)
        self.assertEqual(flowy_store.load(self.dir), data)
        shared = read_shared(self.dir)
        self.assertNotIn("orchestrator", shared)
        self.assertNotIn("session", shared["tasks"]["1"])
        self.assertEqual(read_local(self.dir)["orchestrator"], {"session": "S"})
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["state.json", "state.local.json"])

    def test_save_ports_text_fields(self):
        home = os.environ["HOME"]
        flowy_store.save(self.dir, {"tasks": {"1": {"stage": "blocked", "note": f"{home}/x",
                                                    "flow": {"step": "blocked", "reason": f"no {home}/y"}}}})
        task = read_shared(self.dir)["tasks"]["1"]
        self.assertEqual(task["note"], "~/x")
        self.assertEqual(task["flow"]["reason"], "no ~/y")

    def test_save_order_is_fsync_file_replace_fsync_dir(self):
        ops = FailAt(None)
        data = {"a": 1, "tasks": {"1": {"session": "S"}}}
        flowy_store.save(self.dir, data, ops)
        self.assertEqual(ops.calls, ["fsync_file", "replace", "fsync_dir"] * 2)  # the local file, then state.json
        ops = FailAt(None)
        flowy_store.save(self.dir, dict(data, a=2), ops)  # the local file is unchanged: not rewritten
        self.assertEqual(ops.calls, ["fsync_file", "replace", "fsync_dir"])

    def test_failed_fsync_keeps_old_state(self):
        flowy_store.save(self.dir, {"v": 1})
        with self.assertRaises(OSError):
            flowy_store.save(self.dir, {"v": 2}, FailAt("fsync_file"))
        self.assertEqual(flowy_store.load(self.dir), {"v": 1})

    def test_failed_rename_keeps_old_state_and_no_tmp(self):
        flowy_store.save(self.dir, {"v": 1})
        ops = FailAt("replace")
        with self.assertRaises(OSError):
            flowy_store.save(self.dir, {"v": 2}, ops)
        self.assertEqual(ops.calls, ["fsync_file", "replace"])
        self.assertEqual(flowy_store.load(self.dir), {"v": 1})
        self.assertFalse((self.dir / "state.json.tmp").exists())

    def test_failed_folder_fsync_raises_but_state_is_new(self):
        flowy_store.save(self.dir, {"v": 1})
        with self.assertRaises(OSError):
            flowy_store.save(self.dir, {"v": 2}, FailAt("fsync_dir"))
        self.assertEqual(flowy_store.load(self.dir), {"v": 2})

    def test_leftover_tmp_is_ignored_and_overwritten(self):
        flowy_store.save(self.dir, {"v": 1})
        (self.dir / "state.json.tmp").write_text('{"v": 99, "half')
        self.assertEqual(flowy_store.load(self.dir), {"v": 1})
        flowy_store.save(self.dir, {"v": 2})
        self.assertEqual(flowy_store.load(self.dir), {"v": 2})
        self.assertFalse((self.dir / "state.json.tmp").exists())

    def test_tmp_without_state_loads_none(self):
        (self.dir / "state.json.tmp").write_text("{}")
        self.assertIsNone(flowy_store.load(self.dir))

    def test_corrupt_state_raises(self):
        (self.dir / "state.json").write_text("{not json")  # raw-state-ok
        with self.assertRaises(flowy_store.StoreError):
            flowy_store.load(self.dir)
        (self.dir / "state.json").write_text("[1]")  # raw-state-ok
        with self.assertRaises(flowy_store.StoreError):
            flowy_store.load(self.dir)

    def test_symlink_at_tmp_path_is_not_followed(self):
        victim = self.dir / "victim.txt"
        victim.write_text("keep")
        (self.dir / "state.json.tmp").symlink_to(victim)
        flowy_store.save(self.dir, {"v": 1})
        self.assertEqual(victim.read_text(), "keep")
        self.assertEqual(flowy_store.load(self.dir), {"v": 1})
        self.assertFalse((self.dir / "state.json").is_symlink())

    def test_unserializable_state_leaves_old_state(self):
        flowy_store.save(self.dir, {"v": 1})
        with self.assertRaises(ValueError):
            flowy_store.save(self.dir, {"v": float("nan")})
        self.assertEqual(flowy_store.load(self.dir), {"v": 1})
        self.assertEqual(read_state(self.dir), {"v": 1})


class StateFileTest(unittest.TestCase):
    """bin/flowy_statefile.py: the one loader of state.json (ADR 0076)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name).resolve()
        self.home = self.tmp / "devhome"
        self.home.mkdir()
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        flowy_statefile._REPO_CACHE.clear()
        self.addCleanup(flowy_statefile._REPO_CACHE.clear)
        self.ws = self.tmp / "ws"
        (self.ws / "features" / "f").mkdir(parents=True)
        (self.ws / "flowy.yaml").write_text("name: ws\n")
        register_workspace(self, self.ws)
        self.feature = self.ws / "features" / "f"
        self.data = {"stage": "in-progress", "repo": "/old/x", "tasks": {"1": {"stage": "todo"}}}
        write_state(self.feature, self.data)

    @staticmethod
    def reset(wr):
        wr.reset_mock()
        wr.side_effect = None

    def others(self, got):
        return {k: v for k, v in got.items() if k != "repo"}

    def test_repo_from_workspace_not_from_old_state(self):
        clone = self.tmp / "clone"
        other = self.tmp / "other" / "features" / "f"
        write_state(other, self.data)
        rest = self.others(self.data)
        patch = mock.patch.object(flowy_config, "workspace_repo", autospec=True)
        with patch as wr:
            with self.subTest("a repo"):
                flowy_statefile._REPO_CACHE.clear()
                wr.reset_mock(); wr.side_effect = None
                wr.return_value = clone
                got = flowy_statefile.load(self.feature)
                self.assertEqual(got.get("repo"), str(clone))
                self.assertIsInstance(got.get("repo"), str)
                self.assertEqual(self.others(got), rest)
                wr.assert_called_once()
                arg = wr.call_args.args[0] if wr.call_args.args else wr.call_args.kwargs["ws"]
                self.assertEqual(pathlib.Path(arg).resolve(), self.ws.resolve())
            with self.subTest("no repo declared"):
                flowy_statefile._REPO_CACHE.clear()
                wr.reset_mock(); wr.side_effect = None
                wr.return_value = None
                self.assertEqual(flowy_statefile.load(self.feature), self.data)
            with self.subTest("config error"):
                flowy_statefile._REPO_CACHE.clear()
                wr.reset_mock(); wr.side_effect = None
                wr.side_effect = flowy_config.ConfigError("bad")
                self.assertEqual(flowy_statefile.load(self.feature), self.data)
            wr.reset_mock(); wr.side_effect = None
            wr.return_value = clone
            with self.subTest("unregistered folder"):
                flowy_statefile._REPO_CACHE.clear()
                self.assertEqual(flowy_statefile.load(other).get("repo"), "/old/x")
                wr.assert_not_called()
            with self.subTest("repo=False"):
                flowy_statefile._REPO_CACHE.clear()
                self.assertEqual(flowy_statefile.load(self.feature, repo=False).get("repo"), "/old/x")
                wr.assert_not_called()
            with self.subTest("repo given"):
                flowy_statefile._REPO_CACHE.clear()
                self.assertEqual(flowy_statefile.load(self.feature, repo="/given").get("repo"), "/given")
                wr.assert_not_called()
        with self.subTest("real lookup"):
            flowy_statefile._REPO_CACHE.clear()
            home = self.tmp / "home"
            home.mkdir()
            (self.ws / "flowy.yaml").write_text(f"name: ws\nrepo: {self.tmp / 'a'}\n")
            (self.ws / "flowy.local.yaml").write_text("repo: ~/b\n")
            boom = AssertionError("subprocess in a unit test")
            with mock.patch.dict(os.environ, {"HOME": str(home)}), \
                    mock.patch.object(subprocess, "run", side_effect=boom), \
                    mock.patch.object(subprocess, "Popen", side_effect=boom):
                got = flowy_statefile.load(self.feature)
            self.assertEqual(got.get("repo"), str(home / "b"))
            self.assertEqual(self.others(got), rest)

    def test_load_keeps_reader_errors_and_shape(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        with self.subTest("missing"):
            with self.assertRaises(FileNotFoundError):
                flowy_statefile.load(plain)
        with self.subTest("bad json"):
            (plain / "state.json").write_text("{bad")  # raw-state-ok
            with self.assertRaises(json.JSONDecodeError):
                flowy_statefile.load(plain)
        with self.subTest("not an object"):
            (plain / "state.json").write_text("[1]")  # raw-state-ok
            self.assertEqual(flowy_statefile.load(plain), [1])
        with self.subTest("full state"):
            data = {"stage": "in-progress", "tasks": {"1": {"stage": "todo", "session": "s1"}},
                    "needs": [{"id": "n1", "text": "t"}], "sessions": {"a": "b"}}
            write_state(plain, data)
            got = flowy_statefile.load(plain)
            self.assertEqual(got, read_state(plain))
            self.assertEqual(got, data)

    def test_only_statefile_parses_state_json(self):
        self.assertEqual(direct_reads(_tree_files()), [])
        sj = "state" + ".json"
        samples = {
            "a.py": f'st = json.loads((d / "{sj}").read_text())\n',
            "b.py": f'p = d / "{sj}"\nst = json.loads(p.read_text())\n',
            "c.py": 'a, b = p / "state.md", p / "state.json"\nwith open(b) as f:\n    pass\n',
            "ok.py": f'st = json.loads((d / "{sj}").read_text())  # statefile-ok: test\n',
        }
        found = direct_reads(samples)
        self.assertEqual(sorted({f.split(":")[0] for f in found}), ["a.py", "b.py", "c.py"])
        loc = "state.local" + ".json"
        more = {
            "r.py": f'raw = open(d / "{loc}").read()\n',
            "w.py": f'p = d / "{loc}"\np.with_suffix(".tmp").write_text(x)\nos.replace(tmp, p)\n',
            "w2.py": f'write_durable(d / "{sj}", data, ops)\n',
            "m.py": f'LOCAL = "{loc}"\n"""The {sj} and {loc} files."""\nprint("add {loc} to .gitignore")\n',
        }
        found = direct_reads(more)
        self.assertEqual(sorted({f.split(":")[0] for f in found}), ["r.py", "w.py", "w2.py"])

    # -- the local file (task 4)

    def _local(self, fdir, **kw):
        data = {"dir": os.path.realpath(fdir), "device": flowy_statefile.device_id(create=True)}
        data.update(kw)
        flowy_statefile.local_path(fdir).write_text(json.dumps(data), encoding="utf-8")

    def _old_dir(self, name, state, *, sessions=True):
        d = self.tmp / name
        (d / ".run").mkdir(parents=True)
        (d / "state.json").write_text(json.dumps(state), encoding="utf-8")  # raw-state-ok
        if sessions:
            (d / ".run" / "sessions.jsonl").write_text("{}\n")
        return d

    def test_same_path_on_other_device_is_foreign(self):
        old = {"repo": "/r", "orchestrator": {"session": "S"}, "tasks": {"1": {"stage": "todo", "session": "OLD"}}}
        repo = self.tmp / "wsrepo"
        repo.mkdir()
        other_repo = self.tmp / "otherrepo"
        other_repo.mkdir()

        def run(label, state, *, untracked=True, common=None, local=None, sessions=True, want):
            d = self._old_dir("old-" + label.replace(" ", "-"), state, sessions=sessions)
            if local is not None:
                (d / "state.local.json").write_text(json.dumps(local), encoding="utf-8")

            def git(args, cwd):
                if args[0] == "ls-files":
                    return subprocess.CompletedProcess(args, 1 if untracked else 0, "", "")
                if args[0] == "rev-parse":
                    path = str(common(cwd)) if common else str(cwd)
                    return subprocess.CompletedProcess(args, 0, path + "\n", "")
                return subprocess.CompletedProcess(args, 1, "", "")

            flowy_statefile._REPO_CACHE.clear()
            with mock.patch.object(flowy_statefile, "_git", autospec=True, side_effect=git) as g, \
                    mock.patch.object(flowy_statefile, "workspace_repo_of", return_value=str(repo)):
                with self.subTest(label):
                    self.assertEqual(flowy_statefile.status(d), want)
                    self.assertEqual(flowy_statefile.is_foreign(d), want == "foreign")
                    got = flowy_statefile.load(d, repo=False)
                    if want == "legacy":
                        self.assertEqual(got["tasks"]["1"].get("session"), "OLD")
                    else:
                        self.assertNotIn("session", got["tasks"]["1"])
                    if not sessions:
                        g.assert_not_called()

        device = flowy_statefile.device_id(create=True)
        run("other device", old, local={"dir": os.path.realpath(self.tmp / "old-other-device"), "device": "other"},
            want="foreign")
        run("other dir", old, local={"dir": "/elsewhere", "device": device}, want="foreign")
        run("no sessions", old, sessions=False, want="foreign")
        run("tracked", old, untracked=False, want="foreign")
        old_here = dict(old, repo=str(other_repo))
        run("other common dir", old_here, common=lambda cwd: self.tmp / ("common-" + pathlib.Path(cwd).name),
            want="foreign")
        run("no machine key", {"tasks": {"1": {"stage": "todo"}}}, want="foreign")
        run("empty repo", dict(old, repo=""), want="legacy")
        same = self.tmp / "common"
        run("same common dir", old_here, common=lambda cwd: same, want="legacy")

    def _probe(self, d, *, ls, ws=None, common=None):
        """status of `d` with `ls` = (exit, stderr) for every `ls-files` probe; rev-parse gives `common(cwd)`."""
        def git(args, cwd):
            if args[0] == "ls-files":
                return subprocess.CompletedProcess(args, ls[0], "", ls[1])
            if args[0] == "rev-parse":
                return subprocess.CompletedProcess(args, 0, str(common(cwd) if common else cwd) + "\n", "")
            return subprocess.CompletedProcess(args, 1, "", "")
        with mock.patch.object(flowy_statefile, "_git", autospec=True, side_effect=git), \
                mock.patch.object(flowy_statefile, "workspace_repo_of", return_value=ws):
            return flowy_statefile.status(d)

    def test_probe_failures_and_a_cached_legacy_result_are_checked_again(self):
        old = {"repo": "", "orchestrator": {"session": "S"}, "tasks": {"1": {"stage": "todo", "session": "OLD"}}}
        in_git = self.tmp / "checkout"
        (in_git / ".git").mkdir(parents=True)
        (in_git / ".git" / "index").write_text("one")
        cases = [
            ("probe could not run", self.tmp, (flowy_statefile._PROBE_FAILED, ""), "unknown"),
            ("index file corrupt", in_git, (128, "fatal: index file corrupt"), "unknown"),
            ("not a repository inside a checkout", in_git, (128, "fatal: not a git repository: /gone/.git/wt"),
             "unknown"),
            ("exit 128 with no text inside a checkout", in_git, (128, ""), "unknown"),
            ("outside git, translated text", self.tmp, (128, "fatal: kein Git-Repository"), "legacy"),
            ("untracked inside a checkout", in_git, (1, "error: pathspec did not match"), "legacy"),
        ]
        for label, root, ls, want in cases:
            with self.subTest(label):
                name = "f-" + label.replace(" ", "-").replace(",", "")
                d = self._old_dir(f"checkout/{name}" if root is in_git else name, old)
                self.assertEqual(self._probe(d, ls=ls), want)
        with self.subTest("a broken .git pointer"):
            linked = self.tmp / "linked"
            linked.mkdir()
            (linked / ".git").write_text("gitdir: /gone/.git/worktrees/x\n")
            d = linked / "f"
            (d / ".run").mkdir(parents=True)
            (d / "state.json").write_text(json.dumps(old), encoding="utf-8")  # raw-state-ok
            (d / ".run" / "sessions.jsonl").write_text("{}\n")
            self.assertEqual(self._probe(d, ls=(128, "fatal: not a git repository: /gone/.git/worktrees/x")),
                             "unknown")
        with self.subTest("the session file is removed after a legacy result"):
            d = self._old_dir("cached-removed", old)
            self.assertEqual(self._probe(d, ls=(1, "")), "legacy")
            (d / ".run" / "sessions.jsonl").unlink()
            self.assertEqual(self._probe(d, ls=(1, "")), "foreign")
        with self.subTest("git add of the session file after a legacy result"):
            d = in_git / "added"
            (d / ".run").mkdir(parents=True)
            (d / "state.json").write_text(json.dumps(old), encoding="utf-8")  # raw-state-ok
            (d / ".run" / "sessions.jsonl").write_text("{}\n")
            self.assertEqual(self._probe(d, ls=(1, "")), "legacy")
            tmp = in_git / ".git" / "index.lock"
            tmp.write_text("two, with the session file")
            os.replace(tmp, in_git / ".git" / "index")
            self.assertEqual(self._probe(d, ls=(0, "")), "foreign")
        with self.subTest("the workspace repo changes after a legacy result"):
            repo = self.tmp / "r-same"
            repo.mkdir()
            other = self.tmp / "r-other"
            other.mkdir()
            d = self._old_dir("cached-ws", dict(old, repo=str(repo)))
            common = lambda cwd: self.tmp / ("c-" + pathlib.Path(cwd).name)  # noqa: E731
            self.assertEqual(self._probe(d, ls=(1, ""), ws=str(repo), common=common), "legacy")
            self.assertEqual(self._probe(d, ls=(1, ""), ws=str(other), common=common), "foreign")
        with self.subTest("the recorded repo is retargeted after a legacy result"):
            ws = self.tmp / "r-ws"
            ws.mkdir()
            clone = self.tmp / "r-clone"
            clone.mkdir()
            link = self.tmp / "r-link"
            link.symlink_to(ws)
            d = self._old_dir("cached-link", dict(old, repo=str(link)))
            common = lambda cwd: self.tmp / ("c-" + pathlib.Path(os.path.realpath(cwd)).name)  # noqa: E731
            self.assertEqual(self._probe(d, ls=(1, ""), ws=str(ws), common=common), "legacy")
            link.unlink()
            link.symlink_to(clone)
            self.assertEqual(self._probe(d, ls=(1, ""), ws=str(ws), common=common), "foreign")
            with mock.patch.object(flowy_statefile, "_git", autospec=True,
                                   side_effect=lambda a, c: subprocess.CompletedProcess(
                                       a, 1 if a[0] == "ls-files" else 0,
                                       str(common(c)) + "\n" if a[0] == "rev-parse" else "", "")), \
                    mock.patch.object(flowy_statefile, "workspace_repo_of", return_value=str(ws)):
                self.assertNotIn("session", flowy_statefile.load(d, repo=False)["tasks"]["1"])
                self.assertTrue(flowy_statefile.is_foreign(d))
        with self.subTest("the common dir probe could not run"):
            repo = self.tmp / "r-probe"
            repo.mkdir()
            d = self._old_dir("probe-common", dict(old, repo=str(repo)))

            def git(args, cwd):
                rc = 1 if args[0] == "ls-files" else flowy_statefile._PROBE_FAILED
                return subprocess.CompletedProcess(args, rc, "", "")
            with mock.patch.object(flowy_statefile, "_git", autospec=True, side_effect=git), \
                    mock.patch.object(flowy_statefile, "workspace_repo_of", return_value=str(repo)):
                self.assertEqual(flowy_statefile.status(d), "unknown")

    def test_git_probe_runs_without_git_env_in_a_fixed_locale(self):
        seen = {}

        def run(cmd, **kw):
            seen.update(kw["env"])
            return subprocess.CompletedProcess(cmd, 1, "", "")
        with mock.patch.dict(os.environ, {"GIT_DIR": "/elsewhere/.git", "GIT_INDEX_FILE": "/x", "LANG": "de_DE"}), \
                mock.patch.object(subprocess, "run", side_effect=run):
            flowy_statefile._git(["ls-files"], self.tmp)
        self.assertNotIn("GIT_DIR", seen)
        self.assertNotIn("GIT_INDEX_FILE", seen)
        self.assertEqual(seen["LC_ALL"], "C")

    def test_a_dict_read_stripped_is_not_saved_after_a_later_load_reads_it_as_legacy(self):
        old = {"repo": "", "orchestrator": {"session": "S"}, "tasks": {"1": {"stage": "todo", "session": "OLD"}}}
        d = self._old_dir("flaky", old)
        before = (d / "state.json").read_bytes()  # raw-state-ok

        def load(ls):
            def git(args, cwd):
                return subprocess.CompletedProcess(args, ls, "", "")
            with mock.patch.object(flowy_statefile, "_git", autospec=True, side_effect=git), \
                    mock.patch.object(flowy_statefile, "workspace_repo_of", return_value=None):
                return flowy_statefile.load(d, repo=False)
        stripped = load(flowy_statefile._PROBE_FAILED)  # the locked load: the probe failed once
        self.assertNotIn("session", stripped["tasks"]["1"])
        self.assertEqual(load(1)["tasks"]["1"]["session"], "OLD")  # a later read (a notification) caches legacy
        stripped["stage"] = "in-progress"
        with mock.patch.object(flowy_statefile, "_git", autospec=True,
                               side_effect=lambda a, c: subprocess.CompletedProcess(a, 1, "", "")), \
                mock.patch.object(flowy_statefile, "workspace_repo_of", return_value=None):
            with self.assertRaises(flowy_statefile.StateFileError):
                flowy_statefile.save(d, stripped)
        self.assertEqual((d / "state.json").read_bytes(), before)  # raw-state-ok
        self.assertFalse(flowy_statefile.local_path(d).exists())

    def test_a_probe_that_cannot_run_refuses_writes_and_keeps_the_old_values(self):
        """second-aefe83-1, reviewer-e1be10-1: git unavailable through a whole write (or an index that cannot be
        read inside a checkout) reads like foreign but never strips this device's old machine values."""
        old = {"repo": "", "orchestrator": {"session": "S"}, "needs": [{"id": "q1", "text": "t", "to": "A:B"}],
               "tasks": {"1": {"stage": "todo", "session": "S1", "worktree": "/w/1"}}}
        in_git = self.tmp / "probe-checkout"
        (in_git / ".git").mkdir(parents=True)
        for label, root, rc in (("no git", self.tmp, flowy_statefile._PROBE_FAILED),
                                ("locked index in a checkout", in_git, 128)):
            with self.subTest(label):
                d = self._old_dir(("probe-checkout/" if root is in_git else "") + "nogit-" + label.replace(" ", "-"),
                                  old)
                before = (d / "state.json").read_bytes()  # raw-state-ok
                with mock.patch.object(flowy_statefile, "_git", autospec=True,
                                       side_effect=lambda a, c: subprocess.CompletedProcess(a, rc, "", "")), \
                        mock.patch.object(flowy_statefile, "workspace_repo_of", return_value=None):
                    self.assertEqual(flowy_statefile.status(d), "unknown")
                    self.assertTrue(flowy_statefile.is_foreign(d))
                    data = flowy_statefile.load(d, repo=False)  # the locked load: read like foreign
                    self.assertNotIn("session", data["tasks"]["1"])
                    self.assertNotIn("to", data["needs"][0])
                    data["needs"][0]["answer"] = "yes"
                    with self.assertRaises(flowy_statefile.StateFileError):
                        flowy_statefile.save(d, data)
                    with self.assertRaises(flowy_statefile.StateFileError):
                        flowy_statefile.save(d, dict(data))  # a dict not from load is refused too
                self.assertEqual((d / "state.json").read_bytes(), before)  # raw-state-ok
                self.assertFalse(flowy_statefile.local_path(d).exists())
                with mock.patch.object(flowy_statefile, "_git", autospec=True,
                                       side_effect=lambda a, c: subprocess.CompletedProcess(a, 1, "", "")), \
                        mock.patch.object(flowy_statefile, "workspace_repo_of", return_value=None):
                    got = flowy_statefile.load(d, repo=False)  # git works again: nothing was lost
                    self.assertEqual(got["tasks"]["1"]["session"], "S1")
                    self.assertEqual(got["needs"][0]["to"], "A:B")

    def test_a_dict_read_as_owned_is_not_saved_after_a_later_status_reads_foreign(self):
        """reviewer-e1be10-2: the other branch of the origin check: legacy or local at load, foreign at save."""
        old = {"repo": "", "orchestrator": {"session": "S"}, "tasks": {"1": {"stage": "todo", "session": "OLD"}}}

        def git(rc):
            return mock.patch.object(flowy_statefile, "_git", autospec=True,
                                     side_effect=lambda a, c: subprocess.CompletedProcess(a, rc, "", ""))
        with mock.patch.object(flowy_statefile, "workspace_repo_of", return_value=None):
            with self.subTest("legacy"):
                d = self._old_dir("owned-legacy", old)
                before = (d / "state.json").read_bytes()  # raw-state-ok
                with git(1):
                    data = flowy_statefile.load(d, repo=False)
                self.assertEqual(data["tasks"]["1"]["session"], "OLD")
                with git(0):  # the session file is tracked now: a confirmed foreign status
                    flowy_statefile._LEGACY.clear()
                    self.assertEqual(flowy_statefile.status(d), "foreign")
                    with self.assertRaises(flowy_statefile.StateFileError):
                        flowy_statefile.save(d, data)
                self.assertEqual((d / "state.json").read_bytes(), before)  # raw-state-ok
                self.assertFalse(flowy_statefile.local_path(d).exists())
            with self.subTest("local"):
                d = self.tmp / "owned-local"
                write_state(d, {"stage": "todo", "tasks": {"1": {"stage": "todo", "session": "S1"}}})
                data = flowy_statefile.load(d, repo=False)
                shared, local = (flowy_statefile.state_path(d).read_bytes(),  # raw-state-ok
                                 flowy_statefile.local_path(d).read_bytes())
                with mock.patch.object(flowy_statefile, "device_id", return_value="another"):
                    self.assertEqual(flowy_statefile.status(d), "foreign")
                    with self.assertRaises(flowy_statefile.StateFileError):
                        flowy_statefile.save(d, data)
                self.assertEqual(flowy_statefile.state_path(d).read_bytes(), shared)  # raw-state-ok
                self.assertEqual(flowy_statefile.local_path(d).read_bytes(), local)

    @contextlib.contextmanager
    def unreadable(self, path):
        """`path` cannot be read: mode 0, and where that is not enforced (root) a PermissionError at the read."""
        path.chmod(0)
        try:
            if not os.access(path, os.R_OK):
                yield
                return
            real = pathlib.Path.read_text

            def read_text(self_, *a, **kw):
                if os.path.realpath(self_) == os.path.realpath(path):
                    raise PermissionError(13, "Permission denied", str(self_))
                return real(self_, *a, **kw)
            with mock.patch.object(pathlib.Path, "read_text", read_text):
                yield
        finally:
            path.chmod(0o600)

    def test_device_id_unreadable_is_kept_and_empty_one_is_repaired_once(self):
        h = self.tmp / "h-unreadable"
        path = h / ".config" / "flowy" / "device-id"
        path.parent.mkdir(parents=True)
        path.write_text("abc\n")
        with self.unreadable(path):
            self.assertIsNone(flowy_statefile.device_id(home=h))
            with self.assertRaises(flowy_statefile.StateFileError):
                flowy_statefile.device_id(create=True, home=h)
        self.assertEqual(path.read_text(), "abc\n")
        own = self.home / ".config" / "flowy" / "device-id"
        raw = flowy_statefile.load(self.feature)
        before = flowy_statefile.state_path(self.feature).read_bytes()
        with self.unreadable(own):
            with self.assertRaises(flowy_statefile.StateFileError):
                flowy_statefile.save(self.feature, raw)
        self.assertEqual(flowy_statefile.state_path(self.feature).read_bytes(), before)
        empty = self.tmp / "h-empty"
        (empty / ".config" / "flowy").mkdir(parents=True)
        (empty / ".config" / "flowy" / "device-id").write_text("")
        got = []
        threads = [threading.Thread(target=lambda: got.append(flowy_statefile.device_id(create=True, home=empty)))
                   for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(set(got)), 1)
        self.assertEqual((empty / ".config" / "flowy" / "device-id").read_text().strip(), got[0])

    def test_crash_between_writes_keeps_values(self):
        class FailState(flowy_store.FileOps):
            def replace(self, src, dst):
                if pathlib.Path(dst).name == "state.json":
                    raise OSError("replace failed")
                super().replace(src, dst)

        def tasks(**sessions):
            return {n: {"stage": "todo", **({"session": v} if v else {})} for n, v in sessions.items()}

        with self.subTest("valid local file"):
            d = self.tmp / "crash1"
            write_state(d, {"stage": "implementation", "tasks": tasks(**{"1": "S1"})})
            new = {"stage": "ai-review", "tasks": tasks(**{"1": None, "2": "S2"})}
            with self.assertRaises((OSError, flowy_statefile.StateFileError)):
                flowy_statefile.save(d, new, durable=True, ops=FailState())
            got = flowy_statefile.load(d, repo=False)
            self.assertEqual(got["stage"], "implementation")
            self.assertNotIn("session", got["tasks"]["1"])  # the cleared value does not come back
            self.assertNotIn("2", got["tasks"])  # state.json does not know task 2 yet
        with self.subTest("old file migrates"):
            old = {"stage": "implementation", "orchestrator": {"session": "OLD"},
                   "tasks": tasks(**{"1": "S1"})}
            d = self._old_dir("crash2", old)
            flowy_statefile._REPO_CACHE.clear()
            self.assertEqual(flowy_statefile.status(d), "legacy")
            new = {"stage": "ai-review", "tasks": tasks(**{"1": "S9"})}
            with self.assertRaises((OSError, flowy_statefile.StateFileError)):
                flowy_statefile.save(d, new, durable=True, ops=FailState())
            self.assertEqual(flowy_statefile.status(d), "local")
            got = flowy_statefile.load(d, repo=False)
            self.assertEqual(got["tasks"]["1"]["session"], "S9")
            self.assertNotIn("orchestrator", got)  # the old keys of state.json are ignored now

    def test_merge_takes_machine_keys_only_from_valid_local(self):
        shared = {"stage": "todo", "tasks": {"1": {"stage": "todo"}}, "needs": [{"id": "q1", "text": "t"}]}
        local = {"dir": "/d", "device": "x", "stage": "released", "orchestrator": {"session": "O"},
                 "tasks": {"1": {"session": "S", "worktree": "/w", "stage": "done"}, "9": {"session": "Z"}},
                 "needs": {"q1": {"to": "A:B"}, "gone": {"to": "C:D"}}}
        merged = flowy_statefile.merge(shared, local)
        self.assertEqual(merged["stage"], "todo")
        self.assertEqual(merged["tasks"], {"1": {"stage": "todo", "session": "S", "worktree": "/w"}})
        self.assertEqual(merged["needs"], [{"id": "q1", "text": "t", "to": "A:B"}])
        self.assertEqual(merged["orchestrator"], {"session": "O"})
        self.assertNotIn("dir", merged)
        self.assertEqual(shared["tasks"]["1"], {"stage": "todo"})  # the input is not changed
        part_shared, part_local = flowy_statefile.split(merged, fdir=self.tmp, device="x")
        self.assertEqual(part_shared, shared)
        self.assertEqual(part_local["dir"], os.path.realpath(self.tmp))
        self.assertEqual(part_local["device"], "x")
        self.assertEqual(part_local["tasks"], {"1": {"session": "S", "worktree": "/w"}})
        self.assertEqual(part_local["needs"], {"q1": {"to": "A:B"}})
        self.assertNotIn("repo", flowy_statefile.split(dict(merged, repo="/r"), fdir=self.tmp, device="x",
                                                       keep_repo=False)[1])
        self.assertEqual(flowy_statefile.split(dict(merged, repo="/r"), fdir=self.tmp, device="x")[1]["repo"], "/r")
        self.assertEqual(flowy_statefile.split(merged, fdir=self.tmp, device="x", adopted="T")[1]["adopted"], "T")
        with self.subTest("device id"):
            self.assertIsNone(flowy_statefile.device_id(home=self.tmp / "empty"))
            first = flowy_statefile.device_id(create=True)
            self.assertRegex(first, r"^[0-9a-f]{32}$")
            self.assertEqual(flowy_statefile.device_id(create=True), first)
            path = self.home / ".config" / "flowy" / "device-id"
            self.assertEqual(path.read_text().strip(), first)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            fresh = self.tmp / "fresh"
            got = []
            threads = [threading.Thread(target=lambda: got.append(flowy_statefile.device_id(create=True, home=fresh)))
                       for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(len(set(got)), 1)
            self.assertEqual((fresh / ".config" / "flowy" / "device-id").read_text().strip(), got[0])

    def test_tmp_symlink_is_not_followed_and_empty_device_id_is_replaced(self):
        victim = self.tmp / "victim"
        victim.write_text("keep")
        for name in ("state.local.json.tmp", "state.json.tmp"):
            (self.feature / name).symlink_to(victim)
        flowy_statefile.save(self.feature, flowy_statefile.load(self.feature))
        self.assertEqual(victim.read_text(), "keep")
        fresh = self.tmp / "fresh"
        (fresh / ".config" / "flowy").mkdir(parents=True)
        (fresh / ".config" / "flowy" / "device-id").write_text("")
        got = flowy_statefile.device_id(create=True, home=fresh)
        self.assertTrue(got)
        self.assertEqual((fresh / ".config" / "flowy" / "device-id").read_text().strip(), got)

    def test_symlinked_tasks_folder_gives_no_session_file(self):
        other = self.tmp / "other" / "1" / ".run"
        other.mkdir(parents=True)
        (other / "sessions.jsonl").write_text("{}\n")
        (self.feature / "tasks").symlink_to(self.tmp / "other")
        self.assertEqual(flowy_statefile._session_files(self.feature), [])

    def test_a_stripped_load_is_not_saved_as_local(self):
        raw = flowy_statefile.load(self.feature)
        key = os.path.realpath(self.feature)
        flowy_statefile._LOADED[key] = "foreign"
        with self.assertRaises(flowy_statefile.StateFileError):
            flowy_statefile.save(self.feature, raw)
        self.assertEqual(read_local(self.feature)["dir"], key)


if __name__ == "__main__":
    unittest.main()
