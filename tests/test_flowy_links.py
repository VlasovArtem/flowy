import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import test_flowy_setup

ROOT = Path(__file__).resolve().parent.parent


def _load_flowy_links():
    path = ROOT / "bin" / "flowy_links.py"
    spec = importlib.util.spec_from_file_location("flowy_links", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


def _init_committed_repo(path: Path, filename: str = "README.md") -> str:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init")
    (path / filename).write_text("hello\n")
    _git(path, "add", filename)
    _git(path, "commit", "-m", "initial")
    return _git(path, "rev-parse", "HEAD")


def _write_yaml_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def _make_isolated_flowy_home(home: Path) -> tuple[Path, Path]:
    flowy_home = home / "flowy-home"
    bin_dir = flowy_home / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "bin" / "flowy", bin_dir / "flowy")
    shutil.copy2(ROOT / "bin" / "flowy_links.py", bin_dir / "flowy_links.py")
    for module in (ROOT / "bin").glob("flowy_*.py"):
        shutil.copy2(module, bin_dir / module.name)
    if (ROOT / "bin" / "flowy_version.py").exists():
        shutil.copy2(ROOT / "bin" / "flowy_version.py", bin_dir / "flowy_version.py")
    ws_root = flowy_home / "workspaces"
    ws_root.mkdir(parents=True, exist_ok=True)
    return bin_dir / "flowy", ws_root


@unittest.skipUnless(shutil.which("yq") and shutil.which("git"), "requires yq and git")
class LinkedWorkspacesResolveTest(unittest.TestCase):
    def test_resolves_multiple_valid_links_in_order(self):
        flowy_links = _load_flowy_links()
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            flowy_bin, ws_root = _make_isolated_flowy_home(home)

            owner_repo = home / "repos" / "owner"
            _init_committed_repo(owner_repo)
            alpha_repo = home / "repos" / "alpha"
            alpha_sha = _init_committed_repo(alpha_repo)
            beta_repo = home / "repos" / "beta"
            beta_sha = _init_committed_repo(beta_repo)

            _write_yaml_json(
                ws_root / "owner" / "flowy.yaml",
                {
                    "repo": str(owner_repo),
                    "linked_workspaces": [
                        {"workspace": "alpha", "context": "  produces events  "},
                        {"workspace": "beta"},
                    ],
                },
            )
            _write_yaml_json(ws_root / "alpha" / "flowy.yaml", {"repo": "~/repos/alpha"})
            _write_yaml_json(ws_root / "beta" / "flowy.yaml", {"repo": str(beta_repo)})

            result = flowy_links.resolve_linked_workspaces(
                ws_root / "owner", ws_root=ws_root, home=home
            )
            expected = {
                "workspace": "owner",
                "links": [
                    {
                        "workspace": "alpha",
                        "context": "produces events",
                        "workspace_dir": str((ws_root / "alpha").resolve()),
                        "repo": str(alpha_repo.resolve()),
                        "head": alpha_sha,
                    },
                    {
                        "workspace": "beta",
                        "context": "",
                        "workspace_dir": str((ws_root / "beta").resolve()),
                        "repo": str(beta_repo.resolve()),
                        "head": beta_sha,
                    },
                ],
                "diagnostics": [],
            }
            self.assertEqual(result, expected)
            self.assertEqual(len(result["links"][0]["head"]), 40)
            self.assertEqual(len(result["links"][1]["head"]), 40)

            env = {**os.environ, "HOME": str(home), "FLOWY_WS": "owner"}
            proc = subprocess.run(
                [str(flowy_bin), "ws", "linked_workspaces"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertEqual(json.loads(proc.stdout), expected)

    def test_link_target_uses_local_repo_override(self):
        flowy_links = _load_flowy_links()
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            _, ws_root = _make_isolated_flowy_home(home)
            owner_repo = home / "repos" / "owner"
            owner_repo.mkdir(parents=True)
            alpha_repo = home / "repos" / "alpha"
            alpha_repo.mkdir(parents=True)
            _write_yaml_json(ws_root / "owner" / "flowy.yaml",
                             {"repo": str(owner_repo), "linked_workspaces": [{"workspace": "alpha"}]})
            _write_yaml_json(ws_root / "alpha" / "flowy.yaml", {"repo": "~/repos/old"})
            local = ws_root / "alpha" / "flowy.local.yaml"
            local.write_text("repo: ~/repos/alpha\n")
            with patch.object(flowy_links, "validate_git_repo", autospec=True, return_value="a" * 40):
                result = flowy_links.resolve_linked_workspaces(ws_root / "owner", ws_root=ws_root, home=home)
                self.assertEqual([], result["diagnostics"])
                self.assertEqual([str(alpha_repo)], [link["repo"] for link in result["links"]])
                local.write_text("x: 1\n")
                result = flowy_links.resolve_linked_workspaces(ws_root / "owner", ws_root=ws_root, home=home)
            self.assertEqual([], result["links"])
            self.assertEqual(["invalid_repo"], [d["kind"] for d in result["diagnostics"]])
            self.assertIn(str(local), result["diagnostics"][0]["message"])

    def test_absent_or_empty_links_single_repo_unchanged(self):
        flowy_links = _load_flowy_links()
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            flowy_bin, ws_root = _make_isolated_flowy_home(home)

            absent_repo = home / "repos" / "absent"
            _init_committed_repo(absent_repo)
            empty_repo = home / "repos" / "empty"
            _init_committed_repo(empty_repo)

            _write_yaml_json(ws_root / "absent" / "flowy.yaml", {"repo": str(absent_repo)})
            _write_yaml_json(
                ws_root / "empty" / "flowy.yaml",
                {"repo": str(empty_repo), "linked_workspaces": []},
            )

            for ws_name in ("absent", "empty"):
                res = flowy_links.resolve_linked_workspaces(
                    ws_root / ws_name, ws_root=ws_root, home=home
                )
                expected = {"workspace": ws_name, "links": [], "diagnostics": []}
                self.assertEqual(res, expected)

                env = {**os.environ, "HOME": str(home), "FLOWY_WS": ws_name}
                proc = subprocess.run(
                    [str(flowy_bin), "ws", "linked_workspaces"],
                    capture_output=True,
                    text=True,
                    env=env,
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertEqual(json.loads(proc.stdout), expected)

    def test_reports_malformed_self_duplicate_unknown_and_invalid_links_preserving_usable(self):
        flowy_links = _load_flowy_links()
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            ws_root = home / "workspaces"
            ws_root.mkdir(parents=True)

            owner_repo = home / "repos" / "owner"
            _init_committed_repo(owner_repo)
            valid_repo = home / "repos" / "valid"
            valid_sha = _init_committed_repo(valid_repo)

            # Subdir inside a parent git repo (not a repo root itself)
            parent_git = home / "repos" / "parent_git"
            _init_committed_repo(parent_git)
            subdir_in_parent = parent_git / "nested"
            subdir_in_parent.mkdir()

            # Empty git repo with no commits
            empty_git = home / "repos" / "empty_git"
            empty_git.mkdir(parents=True)
            _git(empty_git, "init")

            _write_yaml_json(ws_root / "valid_ws" / "flowy.yaml", {"repo": str(valid_repo)})
            _write_yaml_json(ws_root / "usable_ws" / "flowy.yaml", {"repo": str(valid_repo)})
            _write_yaml_json(ws_root / "no_repo_ws" / "flowy.yaml", {"github": {}})
            (ws_root / "bad_yaml").mkdir(parents=True)
            (ws_root / "bad_yaml" / "flowy.yaml").write_text("repo: [unclosed\n")
            _write_yaml_json(
                ws_root / "missing_repo_ws" / "flowy.yaml",
                {"repo": str(home / "repos" / "does_not_exist")},
            )
            _write_yaml_json(
                ws_root / "subdir_ws" / "flowy.yaml",
                {"repo": str(subdir_in_parent)},
            )
            _write_yaml_json(
                ws_root / "empty_git_ws" / "flowy.yaml",
                {"repo": str(empty_git)},
            )

            # Unreadable and non-mapping owning flowy.yaml
            (ws_root / "owner").mkdir(parents=True, exist_ok=True)
            (ws_root / "owner" / "flowy.yaml").write_text("repo: [unclosed\n")
            bad_owner_res = flowy_links.resolve_linked_workspaces(
                ws_root / "owner", ws_root=ws_root, home=home
            )
            self.assertEqual(bad_owner_res["workspace"], "owner")
            self.assertEqual(bad_owner_res["links"], [])
            self.assertEqual(len(bad_owner_res["diagnostics"]), 1)
            self.assertEqual(bad_owner_res["diagnostics"][0]["kind"], "malformed")
            self.assertIsNone(bad_owner_res["diagnostics"][0]["index"])

            (ws_root / "owner" / "flowy.yaml").write_text("- not-a-mapping\n")
            with contextlib.redirect_stdout(io.StringIO()) as cli_out:
                rc = flowy_links.main(["resolve", str(ws_root / "owner")])
            self.assertEqual(rc, 0)
            cli_res = json.loads(cli_out.getvalue())
            self.assertEqual(cli_res["workspace"], "owner")
            self.assertEqual(cli_res["links"], [])
            self.assertEqual(cli_res["diagnostics"][0]["kind"], "malformed")

            # Top-level non-list linked_workspaces
            _write_yaml_json(
                ws_root / "owner" / "flowy.yaml",
                {"repo": str(owner_repo), "linked_workspaces": "not-a-list"},
            )
            top_res = flowy_links.resolve_linked_workspaces(
                ws_root / "owner", ws_root=ws_root, home=home
            )
            self.assertEqual(top_res["workspace"], "owner")
            self.assertEqual(top_res["links"], [])
            self.assertEqual(len(top_res["diagnostics"]), 1)
            self.assertEqual(top_res["diagnostics"][0]["kind"], "malformed")
            self.assertIsNone(top_res["diagnostics"][0]["index"])
            self.assertTrue(top_res["diagnostics"][0]["message"])
            self.assertTrue(top_res["diagnostics"][0]["hint"])

            # Mixed entries with one valid workspace
            entries = [
                "not-a-mapping",                        # 0: malformed
                {"context": "missing workspace"},       # 1: malformed
                {"workspace": "../escape"},             # 2: malformed (traversal)
                {"workspace": "a/b"},                   # 3: malformed (slash)
                {"workspace": "valid_ws", "context": 123},  # 4: malformed (non-str context; reserves valid_ws)
                {"workspace": "owner"},                 # 5: self
                {"workspace": "valid_ws", "context": "first"},  # 6: duplicate (first occurrence at 4 won)
                {"workspace": "valid_ws", "context": "dup"},    # 7: duplicate
                {"workspace": "unknown_ws"},            # 8: unknown
                {"workspace": "bad_yaml"},              # 9: invalid_repo (unreadable target flowy.yaml)
                {"workspace": "missing_repo_ws"},       # 10: unavailable
                {"workspace": "subdir_ws"},             # 11: invalid_repo (non-git subdir)
                {"workspace": "empty_git_ws"},          # 12: invalid_repo (empty repo, no commits)
                {"workspace": "no_repo_ws"},            # 13: invalid_repo (missing repo key)
                {"workspace": "usable_ws", "context": "preserved"},  # 14: valid!
            ]
            _write_yaml_json(
                ws_root / "owner" / "flowy.yaml",
                {"repo": str(owner_repo), "linked_workspaces": entries},
            )
            res = flowy_links.resolve_linked_workspaces(
                ws_root / "owner", ws_root=ws_root, home=home
            )
            self.assertEqual(res["workspace"], "owner")
            self.assertEqual(
                res["links"],
                [
                    {
                        "workspace": "usable_ws",
                        "context": "preserved",
                        "workspace_dir": str((ws_root / "usable_ws").resolve()),
                        "repo": str(valid_repo.resolve()),
                        "head": valid_sha,
                    }
                ],
            )
            expected_kinds = [
                (0, "malformed"),
                (1, "malformed"),
                (2, "malformed"),
                (3, "malformed"),
                (4, "malformed"),
                (5, "self"),
                (6, "duplicate"),
                (7, "duplicate"),
                (8, "unknown"),
                (9, "invalid_repo"),
                (10, "unavailable"),
                (11, "invalid_repo"),
                (12, "invalid_repo"),
                (13, "invalid_repo"),
            ]
            diags = res["diagnostics"]
            self.assertEqual([(d["index"], d["kind"]) for d in diags], expected_kinds)
            for d in diags:
                self.assertTrue(d["message"], msg=f"missing message for {d}")
                self.assertTrue(d["hint"], msg=f"missing hint for {d}")


@unittest.skipUnless(shutil.which("yq") and shutil.which("git"), "requires yq and git")
class LinkedWorkspacesDoctorTest(unittest.TestCase):
    def test_doctor_reports_broken_links_and_passes_when_valid_or_absent(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        accounts = setup.flowy_accounts
        args = types.SimpleNamespace(yes=True, zsh_completion=False, claude_account=["default"])
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            settings = home / ".claude" / "settings.json"
            workspaces = home / "workspaces"
            owner_repo = home / "repos" / "owner"
            _init_committed_repo(owner_repo)
            target_repo = home / "repos" / "target"
            _init_committed_repo(target_repo)

            _write_yaml_json(workspaces / "target" / "flowy.yaml", {"repo": str(target_repo)})
            owner_yaml = workspaces / "owner" / "flowy.yaml"
            _write_yaml_json(
                owner_yaml,
                {
                    "repo": str(owner_repo),
                    "linked_workspaces": [
                        {"workspace": "target"},
                        {"workspace": "missing_ws"},
                    ],
                },
            )

            with (
                patch.dict(
                    os.environ,
                    {"XDG_CONFIG_HOME": directory, "ZDOTDIR": directory, "PATH": os.environ.get("PATH", "")},
                    clear=True,
                ),
                patch.object(setup, "HOME", home),
                patch.object(setup, "SETTINGS", settings),
                patch.object(setup, "WSROOT", workspaces),
                patch.object(setup, "TTY", False),
                patch.object(setup, "run", side_effect=lambda *cmd: Path(cmd[-1]).read_text()),
                patch.object(setup.shutil, "which", side_effect=lambda command: command),
                patch.object(accounts, "probe", return_value=accounts.SIGNED_IN),
            ):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(setup.cmd_init(args), 0)
                with contextlib.redirect_stdout(io.StringIO()) as out_broken:
                    rc_broken = setup.cmd_doctor(args)
                self.assertEqual(rc_broken, 1)
                self.assertIn("FAIL [owner] linked_workspaces", out_broken.getvalue())

                _write_yaml_json(
                    owner_yaml,
                    {
                        "repo": str(owner_repo),
                        "linked_workspaces": [{"workspace": "target"}],
                    },
                )
                with contextlib.redirect_stdout(io.StringIO()) as out_valid:
                    rc_valid = setup.cmd_doctor(args)
                self.assertEqual(rc_valid, 0)
                self.assertIn("ok   [owner] linked_workspaces (1)", out_valid.getvalue())

                _write_yaml_json(owner_yaml, {"repo": str(owner_repo)})
                with contextlib.redirect_stdout(io.StringIO()) as out_absent:
                    rc_absent = setup.cmd_doctor(args)
                self.assertEqual(rc_absent, 0)
                self.assertNotIn("linked_workspaces", out_absent.getvalue())


@unittest.skipUnless(shutil.which("yq") and shutil.which("git"), "requires yq and git")
class LinkedNameTest(unittest.TestCase):
    """Linked workspaces by the registered name, through flowy_config (ADR 0071)."""

    def setUp(self):
        import sys
        if str(ROOT / "bin") not in sys.path:
            sys.path.insert(0, str(ROOT / "bin"))
        import flowy_config
        self.config = flowy_config
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()
        self.root = self.home / "workspaces"
        self.root.mkdir()
        patcher = patch.object(flowy_config, "WSROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_symlinked_and_renamed_link_target(self):
        flowy_links = _load_flowy_links()
        owner_repo, target_repo = self.home / "repos" / "owner", self.home / "repos" / "target"
        _init_committed_repo(owner_repo)
        sha = _init_committed_repo(target_repo)
        real = self.home / "svc" / "specs"
        _write_yaml_json(real / "flowy.yaml", {"name": "tgt", "repo": str(target_repo)})
        (self.root / "reg").symlink_to(real)
        _write_yaml_json(self.root / "owner" / "flowy.yaml",
                         {"repo": str(owner_repo), "linked_workspaces": [{"workspace": "tgt"}]})
        res = flowy_links.resolve_linked_workspaces(self.root / "owner", home=self.home)
        self.assertEqual([], res["diagnostics"])
        self.assertEqual([("tgt", str(real.resolve()), sha)],
                         [(l["workspace"], l["workspace_dir"], l["head"]) for l in res["links"]])

    @staticmethod
    def run_analyze(inproc, feature, repo):
        """analyze_inproc.run_analyze, with `yq` really run (the registry reads flowy.yaml files)."""
        import sys
        real_run = subprocess.run
        module = inproc._load()

        def fake_run(argv, *args, **kwargs):
            if argv and argv[0] == "yq":
                return real_run(argv, *args, **kwargs)
            if argv == ["git", "rev-parse", "--show-toplevel"]:
                return subprocess.CompletedProcess(argv, 0, f"{repo.resolve()}\n", "")
            if argv[:2] == ["git", "--literal-pathspecs"]:
                return subprocess.CompletedProcess(argv, 0, b"", b"")
            return subprocess.CompletedProcess(argv, 0, "none in repo\n", "")

        with patch.object(module.subprocess, "run", fake_run), patch.object(sys, "argv", ["flowy-analyze", str(feature)]), \
                contextlib.redirect_stdout(io.StringIO()):
            return module.main()

    def test_analyze_owner_name_from_registry(self):
        import sys
        from tests import analyze_inproc
        from tests.test_flowy_analyze import AnalyzeFixture, PLAN, SPECS, TASK
        repo = self.home / "repos" / "svc"
        _init_committed_repo(repo)
        real = self.home / "svc" / "specs"
        _write_yaml_json(real / "flowy.yaml", {"repo": str(repo), "commands": {},
                                               "linked_workspaces": [{"workspace": "other"}]})
        (self.root / "reg").symlink_to(real)
        feat = real / "features" / "f"
        for name, text in (("0_specs.md", SPECS), ("1_plan.md", PLAN), ("tasks/1/0_plan.md", TASK)):
            (feat / name).parent.mkdir(parents=True, exist_ok=True)
            (feat / name).write_text(text, encoding="utf-8")
        calls = []
        links_module = sys.modules.get("flowy_links") or __import__("flowy_links")

        def record(ws_dir, *args, **kwargs):
            calls.append((Path(ws_dir), kwargs.get("ws_root")))
            return {"links": []}

        with patch.object(links_module, "resolve_linked_workspaces", record), \
                patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.home / "xdg")}):
            self.run_analyze(analyze_inproc, feat.resolve(), repo)
        self.assertEqual(1, len(calls), calls)
        ws_dir, ws_root = calls[0]
        self.assertEqual(("reg", self.root), (ws_dir.name, ws_dir.parent))  # not `specs`, not `svc`
        self.assertIn(ws_root, (None, self.root))
