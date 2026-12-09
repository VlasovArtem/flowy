import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FLOWY_LINKED = ROOT / "bin" / "flowy-linked"


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return res.stdout.strip()


def _write_yaml_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def _run_linked(*args: str, home: Path | None = None, cwd: Path | None = None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "FLOWY_CONFIG"}
    if home is not None:
        env["HOME"] = str(home)
    return subprocess.run(
        [str(FLOWY_LINKED), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(cwd) if cwd is not None else None,
    )


def _setup_workspace_pair(tmp: Path) -> tuple[Path, Path, Path]:
    """Create isolated workspaces root with owner and linked workspace dirs."""
    ws_root = tmp / "workspaces"
    owner_ws = ws_root / "owner"
    linked_ws = ws_root / "producer"
    owner_repo = tmp / "repos" / "owner"
    linked_repo = tmp / "repos" / "producer"

    owner_repo.mkdir(parents=True, exist_ok=True)
    _git(owner_repo, "init")
    (owner_repo / "README.md").write_text("owner\n")
    _git(owner_repo, "add", "README.md")
    _git(owner_repo, "commit", "-m", "owner init")

    linked_repo.mkdir(parents=True, exist_ok=True)
    _git(linked_repo, "init")

    _write_yaml_json(
        owner_ws / "flowy.yaml",
        {
            "repo": str(owner_repo),
            "linked_workspaces": [
                {"workspace": "producer", "context": "event producer"},
            ],
        },
    )
    _write_yaml_json(linked_ws / "flowy.yaml", {"repo": str(linked_repo)})
    return owner_ws, linked_ws, linked_repo


@unittest.skipUnless(shutil.which("yq") and shutil.which("git"), "requires yq and git")
class LinkedInspectTest(unittest.TestCase):
    def test_grep_and_read_use_committed_sha_ignoring_working_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            owner_ws, _linked_ws, linked_repo = _setup_workspace_pair(home)

            # Commit A
            (linked_repo / "src").mkdir(parents=True, exist_ok=True)
            (linked_repo / "src" / "events.py").write_text(
                "VERSION = 'v1'\nEVENT_TOKEN = 'COMMIT_A_ONLY'\n"
            )
            _git(linked_repo, "add", "src/events.py")
            _git(linked_repo, "commit", "-m", "commit A")
            sha_a = _git(linked_repo, "rev-parse", "HEAD")

            # Commit B (HEAD), including a colon-containing and non-ASCII path
            (linked_repo / "src" / "events.py").write_text(
                "VERSION = 'v2'\nEVENT_TOKEN = 'COMMIT_B_HEAD'\n"
            )
            colon_path = "src/v1:events_ü.py"
            (linked_repo / colon_path).write_text("SPECIAL = 'COLON_NONASCII_MATCH'\n")
            _git(linked_repo, "add", "src/events.py", colon_path)
            _git(linked_repo, "commit", "-m", "commit B")
            sha_b = _git(linked_repo, "rev-parse", "HEAD")

            # Uncommitted edits to tracked file + untracked file with sentinel
            (linked_repo / "src" / "events.py").write_text(
                "VERSION = 'dirty'\nEVENT_TOKEN = 'DIRTY_WORKTREE_SENTINEL'\n"
            )
            (linked_repo / "src" / "untracked.py").write_text(
                "SECRET = 'DIRTY_WORKTREE_SENTINEL'\n"
            )

            # list (text and json), including --ws . with cwd=owner_ws
            list_dot = _run_linked("list", "--ws", ".", home=home, cwd=owner_ws)
            self.assertEqual(list_dot.returncode, 0, list_dot.stderr)
            self.assertIn("producer", list_dot.stdout)
            self.assertIn(sha_b[:7], list_dot.stdout)

            list_text = _run_linked("list", "--ws", str(owner_ws), home=home)
            self.assertEqual(list_text.returncode, 0, list_text.stderr)
            self.assertIn("producer", list_text.stdout)
            self.assertIn(sha_b[:7], list_text.stdout)

            list_json = _run_linked("list", "--ws", str(owner_ws), "--json", home=home)
            self.assertEqual(list_json.returncode, 0, list_json.stderr)
            list_data = json.loads(list_json.stdout)
            self.assertEqual(len(list_data["links"]), 1)
            self.assertEqual(list_data["links"][0]["workspace"], "producer")
            self.assertEqual(list_data["links"][0]["head"], sha_b)

            # grep at default HEAD ignores working tree and untracked files
            grep_dirty = _run_linked(
                "grep", "producer", "DIRTY_WORKTREE_SENTINEL", "--ws", str(owner_ws), "--json", home=home
            )
            self.assertEqual(grep_dirty.returncode, 0, grep_dirty.stderr)
            self.assertEqual(json.loads(grep_dirty.stdout)["matches"], [])

            grep_head = _run_linked(
                "grep", "producer", "COMMIT_B_HEAD", "--ws", str(owner_ws), "--json", home=home
            )
            self.assertEqual(grep_head.returncode, 0, grep_head.stderr)
            head_matches = json.loads(grep_head.stdout)
            self.assertEqual(head_matches["sha"], sha_b)
            self.assertEqual(len(head_matches["matches"]), 1)
            self.assertEqual(head_matches["matches"][0]["path"], "src/events.py")
            self.assertIn("COMMIT_B_HEAD", head_matches["matches"][0]["text"])

            # grep on colon-containing / non-ASCII path
            grep_colon = _run_linked(
                "grep", "producer", "COLON_NONASCII_MATCH", "--ws", str(owner_ws), "--json", home=home
            )
            self.assertEqual(grep_colon.returncode, 0, grep_colon.stderr)
            colon_matches = json.loads(grep_colon.stdout)["matches"]
            self.assertEqual(len(colon_matches), 1)
            self.assertEqual(colon_matches[0]["path"], colon_path)

            # grep at explicit --rev <commit A>
            grep_a = _run_linked(
                "grep",
                "producer",
                "COMMIT_A_ONLY",
                "--rev",
                sha_a,
                "--ws",
                str(owner_ws),
                "--json",
                home=home,
            )
            self.assertEqual(grep_a.returncode, 0, grep_a.stderr)
            a_matches = json.loads(grep_a.stdout)
            self.assertEqual(a_matches["sha"], sha_a)
            self.assertEqual(len(a_matches["matches"]), 1)
            self.assertIn("COMMIT_A_ONLY", a_matches["matches"][0]["text"])

            # read at default HEAD returns commit B content, not dirty working tree
            read_head = _run_linked(
                "read", "producer", "src/events.py", "--ws", str(owner_ws), "--json", home=home
            )
            self.assertEqual(read_head.returncode, 0, read_head.stderr)
            read_head_data = json.loads(read_head.stdout)
            self.assertEqual(read_head_data["sha"], sha_b)
            self.assertIn("COMMIT_B_HEAD", read_head_data["content"])
            self.assertNotIn("DIRTY_WORKTREE_SENTINEL", read_head_data["content"])

            # read at explicit --rev <commit A>
            read_a = _run_linked(
                "read",
                "producer",
                "src/events.py",
                "--rev",
                sha_a,
                "--ws",
                str(owner_ws),
                "--json",
                home=home,
            )
            self.assertEqual(read_a.returncode, 0, read_a.stderr)
            read_a_data = json.loads(read_a.stdout)
            self.assertEqual(read_a_data["sha"], sha_a)
            self.assertIn("COMMIT_A_ONLY", read_a_data["content"])

    def test_rejects_path_traversal_binary_and_invalid_rev(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            owner_ws, _linked_ws, linked_repo = _setup_workspace_pair(home)

            (linked_repo / "sub").mkdir(parents=True, exist_ok=True)
            (linked_repo / "sub" / "ok.txt").write_text("alpha\nbeta\n")
            (linked_repo / "blob.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02")
            _git(linked_repo, "add", "sub/ok.txt", "blob.bin")
            _git(linked_repo, "commit", "-m", "add text and binary")

            # Add an empty git repo workspace to owner's linked_workspaces
            empty_repo = home / "repos" / "empty"
            empty_repo.mkdir(parents=True, exist_ok=True)
            _git(empty_repo, "init")
            empty_ws = home / "workspaces" / "empty"
            _write_yaml_json(empty_ws / "flowy.yaml", {"repo": str(empty_repo)})
            _write_yaml_json(
                owner_ws / "flowy.yaml",
                {
                    "repo": str(home / "repos" / "owner"),
                    "linked_workspaces": [
                        {"workspace": "producer", "context": "ok"},
                        {"workspace": "empty", "context": "no commits"},
                    ],
                },
            )

            invalid_cases = [
                (("read", "producer", "../escape"), "path traversal is not allowed"),
                (("read", "producer", "/etc/passwd"), "invalid repository-relative path"),
                (("grep", "producer", "alpha", "--path", "../escape"), "path traversal is not allowed"),
                (("grep", "producer", "alpha", "--path", "/etc/passwd"), "invalid repository-relative path"),
                (("read", "producer", "sub"), "expected a file blob"),
                (("read", "producer", "blob.bin"), "binary file"),
                (("read", "producer", "sub/ok.txt", "--rev=--all"), "invalid revision"),
                (("grep", "producer", "alpha", "--rev=--all"), "invalid revision"),
                (("read", "producer", "sub/ok.txt", "--rev", "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"), "cannot resolve commit"),
                (("read", "producer", "does-not-exist.txt"), "path not found"),
                (("read", "empty", "README.md"), "invalid_repo"),
                (("grep", "empty", "anything"), "invalid_repo"),
                (("read", "unknown-ws", "README.md"), "unknown linked workspace"),
                (("grep", "unknown-ws", "anything"), "unknown linked workspace"),
            ]
            for cmd, expected_err in invalid_cases:
                with self.subTest(cmd=cmd):
                    res = _run_linked(*cmd, "--ws", str(owner_ws), home=home)
                    self.assertNotEqual(res.returncode, 0, f"expected failure for {cmd}")
                    self.assertIn(expected_err, res.stderr, f"expected {expected_err!r} in stderr for {cmd}")

            # grep with valid pattern and 0 matches exits 0 with matches: []
            no_match = _run_linked(
                "grep", "producer", "NO_SUCH_TOKEN_XYZ", "--ws", str(owner_ws), "--json", home=home
            )
            self.assertEqual(no_match.returncode, 0, no_match.stderr)
            self.assertEqual(json.loads(no_match.stdout)["matches"], [])

    def test_enforces_output_bounds_and_leaves_repo_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            owner_ws, _linked_ws, linked_repo = _setup_workspace_pair(home)

            lines = [f"line_{i:03d} MATCH_TOKEN {'x' * 40}" for i in range(1, 101)]
            big_file = linked_repo / "big.txt"
            big_file.write_text("\n".join(lines) + "\n")
            _git(linked_repo, "add", "big.txt")
            _git(linked_repo, "commit", "-m", "add big file")

            # Also leave an untracked file in working tree to verify it stays untouched
            dirty_file = linked_repo / "untracked.tmp"
            dirty_file.write_text("keep-me\n")

            def _snapshot() -> dict:
                return {
                    "head": _git(linked_repo, "rev-parse", "HEAD"),
                    "branches": _git(linked_repo, "branch", "-a"),
                    "worktrees": _git(linked_repo, "worktree", "list"),
                    "status": _git(linked_repo, "status", "--porcelain"),
                    "big_bytes": big_file.read_bytes(),
                    "big_mtime": big_file.stat().st_mtime_ns,
                    "dirty_bytes": dirty_file.read_bytes(),
                    "dirty_mtime": dirty_file.stat().st_mtime_ns,
                }

            before = _snapshot()

            # grep bounded by max-matches and max-bytes
            grep_res = _run_linked(
                "grep",
                "producer",
                "MATCH_TOKEN",
                "--max-matches",
                "3",
                "--max-bytes",
                "200",
                "--ws",
                str(owner_ws),
                "--json",
                home=home,
            )
            self.assertEqual(grep_res.returncode, 0, grep_res.stderr)
            grep_data = json.loads(grep_res.stdout)
            self.assertTrue(grep_data["truncated"])
            self.assertLessEqual(len(grep_data["matches"]), 3)
            self.assertGreaterEqual(len(grep_data["matches"]), 1)

            # read bounded by start, end, max-lines, max-bytes
            read_res = _run_linked(
                "read",
                "producer",
                "big.txt",
                "--start",
                "2",
                "--end",
                "50",
                "--max-lines",
                "5",
                "--max-bytes",
                "200",
                "--ws",
                str(owner_ws),
                "--json",
                home=home,
            )
            self.assertEqual(read_res.returncode, 0, read_res.stderr)
            read_data = json.loads(read_res.stdout)
            self.assertTrue(read_data["truncated"])
            self.assertEqual(read_data["start_line"], 2)
            self.assertLessEqual(read_data["end_line"] - read_data["start_line"] + 1, 5)
            self.assertLessEqual(len(read_data["content"].encode("utf-8")), 200)
            self.assertIn("line_002", read_data["content"])

            after = _snapshot()
            self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
