import json
import os
import pathlib
import shutil
import stat
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
COMPLETION_SCRIPT = ROOT / "completions" / "_flowy-state"

EXPECTED_COMMANDS = [
    "sync",
    "show",
    "stage",
    "phase",
    "task",
    "link",
    "need",
    "done",
    "init",
    "orchestrator",
    "stall-branch",
]

ZSH_HARNESS = r"""
compadd() {
  while (( $# > 0 )); do
    case $1 in
      --) shift; break ;;
      -J|-V|-X|-x|-p|-s|-P|-S|-I|-i|-W|-F|-M|-r|-R|-d|-O|-A|-D) shift 2 ;;
      -*) shift ;;
      *) break ;;
    esac
  done
  local item
  for item in "$@"; do
    print -r -- "$item"
  done
}

_describe() {
  while [[ $1 == -* ]]; do
    if [[ $1 == -t ]]; then
      shift 2
    else
      shift
    fi
  done
  shift
  local arr=$1
  local item
  for item in "${(@P)arr}"; do
    print -r -- "${item%%:*}"
  done
}

_directories() {
  print -r -- "__DIRECTORIES__"
}

source "$1"
shift
CURRENT=$1
shift
words=("$@")
_flowy_state
"""


def _write_executable(path: pathlib.Path, content: str) -> None:
    path.write_text(content)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@unittest.skipUnless(shutil.which("zsh"), "zsh not installed")
class FlowyStateCompletionTest(unittest.TestCase):
    def _run_completion(self, words, current, *, env):
        self.assertTrue(COMPLETION_SCRIPT.exists(), f"missing {COMPLETION_SCRIPT}")
        zsh_bin = shutil.which("zsh")
        cmd = [zsh_bin, "-fc", ZSH_HARNESS, "test_harness", str(COMPLETION_SCRIPT), str(current), *words]
        return subprocess.run(cmd, capture_output=True, text=True, env=env)

    def _base_env(self, *, bindir=None, home=None, include_system_path=True):
        env = {"HOME": str(home) if home else os.environ.get("HOME", "/tmp")}
        path_parts = []
        if bindir is not None:
            path_parts.append(str(bindir))
        if include_system_path:
            path_parts.append(os.environ.get("PATH", "/usr/bin:/bin"))
        env["PATH"] = ":".join(path_parts)
        return env

    def test_completion_workspace_feature_task_sync(self):
        self.assertTrue(COMPLETION_SCRIPT.exists(), f"missing {COMPLETION_SCRIPT}")
        syntax = subprocess.run(["zsh", "-n", str(COMPLETION_SCRIPT)], capture_output=True, text=True)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        self.assertEqual(syntax.stderr, "")

        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            bindir = root / "bin"
            bindir.mkdir()
            fdir = root / "features"
            (fdir / "123_demo").mkdir(parents=True)
            (fdir / "456_other").mkdir(parents=True)
            (fdir / "123_demo" / "state.json").write_text(json.dumps({
                "feature": "123_demo",
                "tasks": {
                    "1": {"status": "done"},
                    "2": {"status": "in_progress"},
                },
            }))

            _write_executable(
                bindir / "flowy",
                f"""#!/bin/sh
if [ "$1" = "list" ]; then
  printf 'myws   /tmp/repo   (default)\\n'
  printf 'other  /tmp/other\\n'
  exit 0
fi
if [ "$1" = "ws" ] && [ "$2" = "features" ]; then
  if [ "$FLOWY_WS" = "myws" ]; then
    printf '%s\\n' '{fdir}'
    exit 0
  fi
  exit 1
fi
exit 1
""",
            )
            env = self._base_env(bindir=bindir, home=root)

            # Position 1: workspace names and directories
            r1 = self._run_completion(["flowy-state", ""], 2, env=env)
            self.assertEqual(r1.stderr, "")
            c1 = set(r1.stdout.splitlines())
            self.assertIn("myws", c1)
            self.assertIn("__DIRECTORIES__", c1)

            # Position 2: features for workspace myws
            r2 = self._run_completion(["flowy-state", "myws", ""], 3, env=env)
            self.assertEqual(r2.stderr, "")
            c2 = set(r2.stdout.splitlines())
            self.assertIn("123_demo", c2)
            self.assertIn("456_other", c2)

            # Position 3: task IDs and subcommands
            r3 = self._run_completion(["flowy-state", "myws", "123_demo", ""], 4, env=env)
            self.assertEqual(r3.stderr, "")
            c3 = set(r3.stdout.splitlines())
            self.assertIn("1", c3)
            self.assertIn("2", c3)
            for cmd in EXPECTED_COMMANDS:
                self.assertIn(cmd, c3)

            # Position 4 after task ID 1: offers sync
            r4 = self._run_completion(["flowy-state", "myws", "123_demo", "1", ""], 5, env=env)
            self.assertEqual(r4.stderr, "")
            c4 = set(r4.stdout.splitlines())
            self.assertIn("sync", c4)

            # Position 4 after a subcommand: does not offer sync
            r4_cmd = self._run_completion(["flowy-state", "myws", "123_demo", "show", ""], 5, env=env)
            self.assertEqual(r4_cmd.stderr, "")
            self.assertNotIn("sync", set(r4_cmd.stdout.splitlines()))

    def test_completion_dir_path_and_missing_state(self):
        with tempfile.TemporaryDirectory() as d:
            home = pathlib.Path(d)
            with_state = home / "feat_with_state"
            with_state.mkdir()
            (with_state / "state.json").write_text(json.dumps({
                "feature": "feat_with_state",
                "tasks": {
                    "1": {"status": "done"},
                    "2": {"status": "pending"},
                },
            }))
            no_state = home / "feat_no_state"
            no_state.mkdir()

            env = self._base_env(home=home)

            for dir_arg in (str(with_state), "~/feat_with_state"):
                r2 = self._run_completion(["flowy-state", dir_arg, ""], 3, env=env)
                self.assertEqual(r2.returncode, 0, r2.stderr)
                self.assertEqual(r2.stderr, "")
                c2 = set(r2.stdout.splitlines())
                self.assertIn("1", c2)
                self.assertIn("2", c2)
                for cmd in EXPECTED_COMMANDS:
                    self.assertIn(cmd, c2)

                r3 = self._run_completion(["flowy-state", dir_arg, "1", ""], 4, env=env)
                self.assertEqual(r3.returncode, 0, r3.stderr)
                self.assertEqual(r3.stderr, "")
                self.assertIn("sync", set(r3.stdout.splitlines()))

            for dir_arg in (str(no_state), "~/feat_no_state"):
                r2 = self._run_completion(["flowy-state", dir_arg, ""], 3, env=env)
                self.assertEqual(r2.returncode, 0, r2.stderr)
                self.assertEqual(r2.stderr, "")
                c2 = set(r2.stdout.splitlines())
                for cmd in EXPECTED_COMMANDS:
                    self.assertIn(cmd, c2)
                self.assertNotIn("1", c2)
                self.assertNotIn("2", c2)

    def test_completion_suppresses_errors(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)

            # (a) flowy exits 1 with stderr output
            fail_bin = root / "fail_bin"
            fail_bin.mkdir()
            _write_executable(fail_bin / "flowy", "#!/bin/sh\necho 'boom error' >&2\nexit 1\n")
            env_fail = self._base_env(bindir=fail_bin, home=root)

            for words, cur in ((["flowy-state", ""], 2), (["flowy-state", "myws", ""], 3)):
                r = self._run_completion(words, cur, env=env_fail)
                self.assertEqual(r.stderr, "")
                self.assertNotIn("boom", r.stdout)

            # (b) flowy is absent from PATH
            no_flowy_bin = root / "no_flowy_bin"
            no_flowy_bin.mkdir()
            for tool in ("awk", "python3"):
                found = shutil.which(tool)
                if found:
                    (no_flowy_bin / tool).symlink_to(found)
            env_absent = self._base_env(bindir=no_flowy_bin, home=root, include_system_path=False)

            for words, cur in ((["flowy-state", ""], 2), (["flowy-state", "myws", ""], 3)):
                r = self._run_completion(words, cur, env=env_absent)
                self.assertEqual(r.stderr, "")
                self.assertNotIn("not found", r.stdout.lower())

            # (c) features/ directory is missing
            missing_fdir_bin = root / "missing_fdir_bin"
            missing_fdir_bin.mkdir()
            missing_dir = root / "does_not_exist"
            _write_executable(
                missing_fdir_bin / "flowy",
                f"""#!/bin/sh
if [ "$1" = "ws" ] && [ "$2" = "features" ]; then
  printf '%s\\n' '{missing_dir}'
  exit 0
fi
exit 1
""",
            )
            env_missing = self._base_env(bindir=missing_fdir_bin, home=root)
            for words, cur in (
                (["flowy-state", "myws", ""], 3),
                (["flowy-state", "myws", "123_demo", ""], 4),
            ):
                r = self._run_completion(words, cur, env=env_missing)
                self.assertEqual(r.stderr, "")
                self.assertNotIn("no such file", r.stdout.lower())

            # (d) state.json contains invalid JSON
            bad_feat = root / "bad_feat"
            bad_feat.mkdir()
            (bad_feat / "state.json").write_text("{not valid json")
            r_bad_dir = self._run_completion(["flowy-state", str(bad_feat), ""], 3, env=self._base_env(home=root))
            self.assertEqual(r_bad_dir.stderr, "")
            self.assertNotIn("traceback", r_bad_dir.stdout.lower())
            self.assertNotIn("json", r_bad_dir.stdout.lower())
            for cmd in EXPECTED_COMMANDS:
                self.assertIn(cmd, set(r_bad_dir.stdout.splitlines()))


if __name__ == "__main__":
    unittest.main()
