"""Golden tests for the three extension points: flowy runtime, flowy doc-review, flowy-review engine."""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN, copy_tree, ROOT, stub_bin, use_wsroot, write

sys.path.insert(0, str(BIN))
import flowy_schedule_inputs  # noqa: E402

HAS_YQ = shutil.which("yq") is not None
SYSTEM_PATH = "/usr/bin:/bin"


def make_env(stub_dir, home, extra=None):
    """A fully explicit environment: stub dir (with symlinks to yq/python3 only) first, then system essentials."""
    stub_dir = pathlib.Path(stub_dir)
    for n in ("yq", "python3"):
        w = shutil.which(n)
        if w and not (stub_dir / n).exists():
            (stub_dir / n).symlink_to(w)
    env = {"PATH": ":".join([str(stub_dir)] + SYSTEM_PATH.split(":")), "HOME": str(home),
           "XDG_CONFIG_HOME": str(pathlib.Path(home) / ".config")}  # a developer's real global settings must not leak in
    env.update(extra or {})
    return env


def flowy(*args, env, cwd):
    r = subprocess.run([str(BIN / "flowy"), *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout.strip(), r.stderr


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = pathlib.Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.stubs = pathlib.Path(self.tmp.name) / "stubs"
        self.stubs.mkdir()

    def env(self, **extra):
        return make_env(self.stubs, self.home, extra)

    def test_runtime_harness_forced(self):
        code, out, _ = flowy("runtime", env=self.env(FLOWY_RUNTIME="harness"), cwd=self.tmp.name)
        self.assertEqual((code, out), (0, "harness"))
        # no FLOWY_RUNTIME, no workspace: the global file decides (auto would pick agterm here)
        stub_bin(self.stubs, ["agtermctl"])
        (self.home / ".config" / "flowy").mkdir(parents=True)
        (self.home / ".config" / "flowy" / "config.yaml").write_text("runtime: harness\n")
        code, out, err = flowy("runtime", env=self.env(AGTERM_ENABLED="1"), cwd=self.tmp.name)
        self.assertEqual((code, out), (0, "harness"), err)
        # FLOWY_RUNTIME still wins over the global file
        code, out, err = flowy("runtime", env=self.env(AGTERM_ENABLED="1", FLOWY_RUNTIME="agterm"), cwd=self.tmp.name)
        self.assertEqual((code, out), (0, "agterm"), err)

    def test_runtime_agterm_forced_missing(self):
        code, out, err = flowy("runtime", env=self.env(FLOWY_RUNTIME="agterm"), cwd=self.tmp.name)
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("runtime is agterm but agtermctl is missing", err)

    def test_runtime_invalid(self):
        code, out, err = flowy("runtime", env=self.env(FLOWY_RUNTIME="bogus"), cwd=self.tmp.name)
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("invalid runtime 'bogus'", err)

    def test_runtime_auto_with_stub_agterm(self):
        stub_bin(self.stubs, ["agtermctl"])
        code, out, _ = flowy("runtime", env=self.env(FLOWY_RUNTIME="auto", AGTERM_ENABLED="1"), cwd=self.tmp.name)
        self.assertEqual((code, out), (0, "agterm"))
        code, out, _ = flowy("runtime", env=self.env(FLOWY_RUNTIME="auto"), cwd=self.tmp.name)
        self.assertEqual((code, out), (0, "harness"))
        # stub present but AGTERM_ENABLED not 1 -> harness
        code, out, _ = flowy("runtime", env=self.env(FLOWY_RUNTIME="auto", AGTERM_ENABLED="0"), cwd=self.tmp.name)
        self.assertEqual((code, out), (0, "harness"))

    def layout_home(self, layout):
        """An own flowy home whose workspace `ws` has tick.companion_layout `layout` (None: not set); returns the
        feature dir `<home>/workspaces/ws/features/feat` and the engine bin."""
        home = pathlib.Path(self.tmp.name) / "fh"
        shutil.rmtree(home, ignore_errors=True)
        fbin = copy_tree(BIN, home / "bin")
        repo = pathlib.Path(self.tmp.name) / "repo"
        repo.mkdir(exist_ok=True)
        write(home, "workspaces/ws/flowy.yaml",
              f"repo: {repo}\n" + (f"tick:\n  companion_layout: {layout}\n" if layout is not None else ""))
        fdir = home / "workspaces" / "ws" / "features" / "feat"
        fdir.mkdir(parents=True)
        use_wsroot(self, home / "workspaces")  # the in-process name lookup reads this registry (ADR 0071)
        return fdir, fbin

    @unittest.skipUnless(HAS_YQ, "yq is required")
    def test_layout_option_default_standard(self):
        for layout, want in ((None, "standard"), ("tui", "tui"), ("standard", "standard")):
            with self.subTest(layout=layout):
                fdir, fbin = self.layout_home(layout)
                with mock.patch.object(flowy_schedule_inputs, "BIN", fbin):
                    self.assertEqual(flowy_schedule_inputs.companion_layout(fdir), want)

    @unittest.skipUnless(HAS_YQ, "yq is required")
    def test_layout_invalid_rejected(self):
        fdir, fbin = self.layout_home("fancy")
        env = self.env(FLOWY_WS="ws")
        r = subprocess.run([str(fbin / "flowy"), "ws", "tick.companion_layout"], cwd=self.tmp.name, env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")
        self.assertIn("invalid tick.companion_layout 'fancy' (standard | tui)", r.stderr)
        with self.subTest("valid values and the default"):
            for layout, want in (("tui", "tui"), (None, "standard")):
                fdir, fbin = self.layout_home(layout)
                r = subprocess.run([str(fbin / "flowy"), "ws", "tick.companion_layout"], cwd=self.tmp.name, env=env,
                                   capture_output=True, text=True, timeout=60)
                self.assertEqual((r.returncode, r.stdout.strip()), (0, want), r.stderr)

    @unittest.skipUnless(HAS_YQ, "yq is required")
    def test_layout_false_and_null_rejected(self):
        env = self.env(FLOWY_WS="ws")
        for value in ("false", "null"):
            with self.subTest(value=value):
                fdir, fbin = self.layout_home(value)
                r = subprocess.run([str(fbin / "flowy"), "ws", "tick.companion_layout"], cwd=self.tmp.name, env=env,
                                   capture_output=True, text=True, timeout=60)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(f"invalid tick.companion_layout '{value}'", r.stderr)
                with mock.patch.object(flowy_schedule_inputs, "BIN", fbin):
                    with self.assertRaises(flowy_schedule_inputs.InputError):
                        flowy_schedule_inputs.companion_layout(fdir)

    def test_doc_review(self):
        stub_bin(self.stubs, ["agtermctl"])
        ann = pathlib.Path(self.tmp.name) / "ann"
        script = write(ann, "scripts/webrev.py", "#!/bin/sh\nexit 0\n")
        script.chmod(0o755)
        env = self.env(FLOWY_ANNOTATE=str(ann), FLOWY_RUNTIME="agterm", AGTERM_ENABLED="1")
        code, out, _ = flowy("doc-review", env=env, cwd=self.tmp.name)
        self.assertEqual((code, out), (0, f"annotate-document {ann}"))
        env = self.env(FLOWY_ANNOTATE=str(ann), FLOWY_RUNTIME="harness")
        code, out, _ = flowy("doc-review", env=env, cwd=self.tmp.name)
        self.assertEqual((code, out), (0, "claude"))
        # annotate dir without an executable webrev.py -> claude even on agterm
        script.chmod(0o644)
        env = self.env(FLOWY_ANNOTATE=str(ann), FLOWY_RUNTIME="agterm", AGTERM_ENABLED="1")
        code, out, _ = flowy("doc-review", env=env, cwd=self.tmp.name)
        self.assertEqual((code, out), (0, "claude"))


    VALID = (("", 3), ("tick:\n  max_fixes: null\n", 3), ("tick:\n  max_fixes:\n", 3),
             ("tick:\n  max_fixes: 5\n", 5), ("tick:\n  max_fixes: 1\n", 1), ("tick:\n  max_fixes: 10\n", 10))
    INVALID = ("0", "11", "-1", "true", "3.0", '""', "abc", "2.5")

    @unittest.skipUnless(HAS_YQ, "yq is required")
    def test_max_fixes_setting(self):
        base = pathlib.Path(self.tmp.name)
        fh, repo = base / "flowy", base / "repo"
        repo.mkdir()
        copy_tree(BIN, fh / "bin")
        feature = fh / "workspaces" / "ws" / "features" / "feat"
        feature.mkdir(parents=True)
        env = self.env(FLOWY_WS="ws")
        reader = ("import sys; sys.path.insert(0, sys.argv[1]); import flowy_schedule_inputs as m\n"
                  "try:\n    print(m.max_fixes(sys.argv[2]))\n"
                  "except m.InputError as exc:\n    print('ERR', exc); sys.exit(3)\n")

        def read(extra):
            write(fh, "workspaces/ws/flowy.yaml", f"repo: {repo}\n{extra}")
            ws = subprocess.run([str(fh / "bin" / "flowy"), "ws", "tick.max_fixes"], cwd=repo, env=env,
                                capture_output=True, text=True, timeout=60)
            py = subprocess.run([sys.executable, "-I", "-c", reader, str(fh / "bin"), str(feature)], cwd=repo,
                                env=env, capture_output=True, text=True, timeout=60)
            return ws, py

        for yaml, expected in self.VALID:
            with self.subTest(yaml=yaml):
                ws, py = read(yaml)
                self.assertEqual((ws.returncode, ws.stdout.strip()), (0, str(expected)), ws.stderr)
                self.assertEqual((py.returncode, py.stdout.strip()), (0, str(expected)), py.stderr)
        for text in self.INVALID:
            with self.subTest(invalid=text):
                ws, py = read(f"tick:\n  max_fixes: {text}\n")
                self.assertNotEqual(ws.returncode, 0)
                self.assertEqual(ws.stdout.strip(), "")
                self.assertIn("invalid tick.max_fixes", ws.stderr)
                self.assertEqual(py.returncode, 3, py.stdout + py.stderr)
                self.assertIn("tick.max_fixes", py.stdout)


@unittest.skipUnless(HAS_YQ, "yq is required")
class ReviewEngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.home = base / "home"
        self.home.mkdir()
        self.stubs = base / "stubs"
        self.stubs.mkdir()
        # an isolated flowy home with one workspace, so the config comes from a controlled flowy.yaml
        self.fh = base / "flowy"
        copy_tree(BIN, self.fh / "bin")
        self.repo = base / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.base = base

    def set_config(self, engine):
        yaml = f"repo: {self.repo}\n"
        if engine is not None:
            yaml += f"review:\n  engine: {engine}\n"
        write(self.fh, "workspaces/ws/flowy.yaml", yaml)

    def engine(self, **extra):
        env = make_env(self.stubs, self.home, dict(extra, FLOWY_WS="ws"))
        r = subprocess.run([str(self.fh / "bin" / "flowy-review"), "engine"], cwd=self.repo, env=env,
                           capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout.strip(), r.stderr

    def test_review_engine(self):
        self.set_config(None)
        stubs = stub_bin(self.base / "rm", ["revmux"])
        code, out, _ = self.engine(FLOWY_REVMUX_BIN=str(stubs / "revmux"))
        self.assertEqual((code, out), (0, "revmux"))
        code, out, _ = self.engine()
        self.assertEqual((code, out), (0, "builtin"))
        # revmux on PATH, auto -> revmux
        stub_bin(self.stubs, ["revmux"])
        code, out, _ = self.engine()
        self.assertEqual((code, out), (0, "revmux"))

    def test_review_engine_forced_builtin(self):
        self.set_config("builtin")
        stub_bin(self.stubs, ["revmux"])
        code, out, _ = self.engine()
        self.assertEqual((code, out), (0, "builtin"))

    def test_review_engine_revmux_missing(self):
        self.set_config("revmux")
        code, out, err = self.engine()
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("review.engine is 'revmux' but revmux is not on PATH", err)

    def test_review_engine_invalid(self):
        self.set_config("bogus")
        code, out, err = self.engine()
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("invalid review.engine", err)


if __name__ == "__main__":
    unittest.main()
