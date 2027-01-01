"""bin/flowy-portable: list and rewrite home paths in the shared files of a feature (ADR 0077)."""
import contextlib
import fcntl
import importlib.machinery
import importlib.util
import io
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN

SCRIPT = str(BIN / "flowy-portable")


def load():
    loader = importlib.machinery.SourceFileLoader("flowy_portable_test", SCRIPT)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    with mock.patch.object(sys, "path", [str(BIN), *sys.path]):
        loader.exec_module(module)
    return module


class PortableTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.h = str(self.home)
        env = mock.patch.dict(os.environ, {"HOME": self.h})
        env.start()
        self.addCleanup(env.stop)
        self.fdir = self.home / "git" / "flowy" / "workspaces" / "w" / "features" / "1_x"
        self.fdir.mkdir(parents=True)

    def put(self, rel, text, base=None):
        path = (base or self.fdir) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        return path

    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = load().main(list(args))
        return rc, out.getvalue()

    def test_portable_check_and_fix(self):
        h = self.h
        self.put("log.md", f"a\nsee {h}/git/x/a.py\n")
        self.put("tasks/1/result.md", f"ran {h}/git/x/r.py\n")
        self.put("validate/results/unit.json", f'{{"command": "python3 {h}/git/x/t.py"}}\n')
        self.put("0_specs.md", f"x\ny\n{h}/git/s.md\n")
        self.put("tasks/1/0_plan.md", f"{h}/git/p.md\n")

        def run(cmd):
            p = subprocess.run([sys.executable, SCRIPT, cmd, str(self.fdir)], capture_output=True, text=True,
                               env=dict(os.environ, HOME=h))
            return p.returncode, p.stdout
        rc, out = run("check")
        self.assertEqual(rc, 1, out)
        self.assertIn(f"log.md:2: {h}/git/x/a.py", out)
        self.assertEqual(len(out.strip().splitlines()), 5, out)
        self.assertIn(h, (self.fdir / "log.md").read_text())
        rc, out = run("fix")
        self.assertEqual(rc, 1, out)
        self.assertIn("fixed log.md:2", out)
        self.assertIn("fixed tasks/1/result.md:1", out)
        self.assertIn("0_specs.md:3:", out)
        self.assertIn("(not changed: hashed)", out)
        self.assertEqual((self.fdir / "log.md").read_text(), "a\nsee ~/git/x/a.py\n")
        self.assertIn("python3 ~/git/x/t.py", (self.fdir / "validate/results/unit.json").read_text())
        rc, out = run("check")
        self.assertEqual(rc, 1, out)
        self.assertEqual(sorted(x.split(":")[0] for x in out.strip().splitlines()),
                         ["0_specs.md", "tasks/1/0_plan.md"])

    def test_hashed_files_only_reported(self):
        h = self.h
        rels = ["0_specs.md", "1_plan.md", "tasks/1/0_plan.md", "adr/0001-x.md", "reviews/r1.md", "state.json"]
        for rel in rels:
            self.put(rel, f"{h}/git/x\n")
        self.put("log.md", f"{h}/git/x\n")
        old = {}
        for rel in rels:
            os.utime(self.fdir / rel, (1000, 1000))
            st = (self.fdir / rel).stat()
            old[rel] = ((self.fdir / rel).read_bytes(), st.st_mtime_ns)
        rc, out = self.run_main("fix", str(self.fdir))
        self.assertEqual(rc, 1, out)
        for rel in rels:
            st = (self.fdir / rel).stat()
            self.assertEqual(((self.fdir / rel).read_bytes(), st.st_mtime_ns), old[rel], rel)
            reason = "engine state" if rel == "state.json" else "hashed"
            self.assertTrue(any(x.startswith(f"{rel}:") and x.endswith(f"(not changed: {reason})")
                                for x in out.splitlines()), (rel, out))
        self.assertEqual((self.fdir / "log.md").read_text(), "~/git/x\n")

    def test_symlinks_never_followed(self):
        h = self.h
        out_dir = self.tmp / "out"
        self.put("notes.md", f"{h}/a\n", base=out_dir)
        self.put("d/a.md", f"{h}/b\n", base=out_dir)
        (self.fdir / "link.md").symlink_to(out_dir / "notes.md")
        (self.fdir / "dir").symlink_to(out_dir / "d")
        self.put("log.md", "clean\n")
        before = {p: p.read_bytes() for p in (out_dir / "notes.md", out_dir / "d/a.md")}
        for cmd in ("check", "fix"):
            rc, out = self.run_main(cmd, str(self.fdir))
            self.assertEqual(rc, 0, out)
            self.assertNotIn("link.md", out)
            self.assertNotIn("a.md", out)
        for p, data in before.items():
            self.assertEqual(p.read_bytes(), data)
        self.assertTrue((self.fdir / "link.md").is_symlink())

    def test_local_and_binary_files_skipped(self):
        h = self.h
        for rel in (".run/brief.md", "inbox/i.json", "validate/logs/u.log", "cost/s.json", "state.local.json"):
            self.put(rel, f"{h}/x\n")
        self.put("nul.md", f"{h}/x\n\0".encode())
        self.put("bad.md", b"\xff\xfe " + f"{h}/x\n".encode())
        self.put("cost.md", f"{h}/x\n")
        rc, out = self.run_main("check", str(self.fdir))
        self.assertEqual(rc, 1, out)
        self.assertEqual([x.split(":")[0] for x in out.strip().splitlines()], ["cost.md"], out)
        rc, out = self.run_main("fix", str(self.fdir))
        self.assertEqual(rc, 0, out)
        self.assertEqual((self.fdir / "cost.md").read_text(), "~/x\n")
        for rel in (".run/brief.md", "inbox/i.json", "validate/logs/u.log", "cost/s.json", "state.local.json"):
            self.assertEqual((self.fdir / rel).read_text(), f"{h}/x\n", rel)
        self.assertIn(h.encode(), (self.fdir / "nul.md").read_bytes())
        self.assertIn(h.encode(), (self.fdir / "bad.md").read_bytes())

    def test_fix_refused_while_locked(self):
        h = self.h
        text = f"{h}/x\n"
        self.put("log.md", text)
        with mock.patch.dict(os.environ, {"FLOWY_STATE_LOCK_TIMEOUT": "0"}):
            with open(self.fdir / ".state.lock", "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                rc, out = self.run_main("fix", str(self.fdir))
                self.assertEqual(rc, 1, out)
                self.assertIn("flowy-portable: lock busy: .state.lock", out)
                self.assertEqual((self.fdir / "log.md").read_text(), text)
            with open(self.fdir / "coordinator.lock", "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                rc, out = self.run_main("fix", str(self.fdir))
                self.assertEqual(rc, 1, out)
                self.assertIn("flowy-portable: a coordinator runs this feature: stop it first", out)
                self.assertEqual((self.fdir / "log.md").read_text(), text)
            (self.fdir / "coordinator.lock").unlink()
            rc, out = self.run_main("fix", str(self.fdir))
            self.assertEqual(rc, 0, out)
            self.assertEqual((self.fdir / "log.md").read_text(), "~/x\n")

    def test_task_local_files_and_unsafe_locks(self):
        h = self.h
        for rel in ("tasks/1/validate/logs/unit.log", "tasks/1/cost/s.json"):
            self.put(rel, f"{h}/x\n")
        rc, out = self.run_main("fix", str(self.fdir))
        self.assertEqual(rc, 0, out)
        self.assertEqual((self.fdir / "tasks/1/cost/s.json").read_text(), f"{h}/x\n")
        self.assertEqual((self.fdir / "tasks/1/validate/logs/unit.log").read_text(), f"{h}/x\n")
        outside = self.tmp / "outside.lock"
        (self.fdir / ".state.lock").unlink(missing_ok=True)
        (self.fdir / ".state.lock").symlink_to(outside)
        rc, out = self.run_main("fix", str(self.fdir))
        self.assertEqual(rc, 1, out)
        self.assertFalse(outside.exists())

    def test_write_refuses_changed_file_and_linked_dir(self):
        mod = load()
        p = self.put("log.md", f"{self.h}/x\n")
        st = os.lstat(p)
        sig = (st.st_ino, st.st_size, st.st_mtime_ns)
        p.write_text(f"{self.h}/x\nmore\n")
        self.assertFalse(mod.write(self.fdir, "log.md", "~/x\n", sig))
        out = self.tmp / "out"
        out.mkdir()
        (out / "result.md").write_text("keep")
        (self.fdir / "d").symlink_to(out)
        self.assertFalse(mod.write(self.fdir, "d/result.md", "bad", (0, 0, 0)))
        self.assertEqual((out / "result.md").read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
