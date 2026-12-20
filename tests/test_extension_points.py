"""Golden tests for the three extension points: flowy runtime, flowy doc-review, flowy-review engine."""
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

from tests.helpers import BIN, ROOT, stub_bin, write

HAS_YQ = shutil.which("yq") is not None
SYSTEM_PATH = "/usr/bin:/bin"


def make_env(stub_dir, home, extra=None):
    """A fully explicit environment: stub dir (with symlinks to yq/python3 only) first, then system essentials."""
    stub_dir = pathlib.Path(stub_dir)
    for n in ("yq", "python3"):
        w = shutil.which(n)
        if w and not (stub_dir / n).exists():
            (stub_dir / n).symlink_to(w)
    env = {"PATH": ":".join([str(stub_dir)] + SYSTEM_PATH.split(":")), "HOME": str(home)}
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
        shutil.copytree(BIN, self.fh / "bin", ignore=shutil.ignore_patterns("__pycache__"))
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
