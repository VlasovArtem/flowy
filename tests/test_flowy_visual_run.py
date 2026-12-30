"""flowy-visual run: the real script in a temp git repo, finding its workspace through `flowy ws dir`."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT
from tests.test_flowy_visual import QUARTER, marks, png

PAGE = ('<!DOCTYPE html><meta charset="utf-8"><style>html,body{margin:0}'
        '#s{width:100px;height:80px;background:linear-gradient(90deg,#c33 50%,#36c 50%)}</style><div id="s"></div>\n')
DESIGN = """repo: {repo}
design:
  reference: {{html: page.html}}
  screens:
    same:
      reference: {{png: ref/same.png}}
      app: cp ref/same.png {{out}}
    far:
      reference: {{png: ref/far.png}}
      app: cp ref/other.png {{out}}
      max_score: 0.05
    blank:
      reference: {{png: ref/blank.png}}
      app: cp ref/one-colour.png {{out}}
    broken:
      reference: {{png: ref/same.png}}
      app: exit 3; {{out}}
    sparse:
      reference: {{png: ref/sparse.png}}
      app: cp ref/sparse-app.png {{out}}
      max_score: 0.05
    page:
      size: 100x80
      reference: {{select: "#s"}}
      app: {{html: page.html, select: "#s"}}
"""


def two_colours(a, b, size=20):
    return [[a if x < size // 2 else b for x in range(size)] for _ in range(size)]


class RunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.repo = base / "repo"
        (self.repo / "ref").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        shutil.copytree(ROOT / "bin", base / "engine" / "bin", ignore=shutil.ignore_patterns("__pycache__"))
        for name, text in (("w", DESIGN.format(repo=self.repo)), ("plain", f"repo: {self.repo}\n")):
            ws = base / "engine" / "workspaces" / name
            ws.mkdir(parents=True)
            (ws / "flowy.yaml").write_text(text)
        self.script = base / "engine" / "bin" / "flowy-visual"
        (self.repo / "page.html").write_text(PAGE)
        png(self.repo / "ref/same.png", two_colours((200, 0, 0), (0, 0, 200)))
        png(self.repo / "ref/far.png", two_colours((200, 0, 0), (0, 0, 200)))
        png(self.repo / "ref/other.png", two_colours((0, 200, 0), (250, 250, 0)))
        png(self.repo / "ref/blank.png", two_colours((200, 0, 0), (0, 0, 200)))
        png(self.repo / "ref/sparse.png", marks())
        png(self.repo / "ref/sparse-app.png", marks(QUARTER))
        png(self.repo / "ref/one-colour.png", two_colours((9, 9, 9), (9, 9, 9)))

    def run_cli(self, *args, ws="w"):
        env = dict(os.environ, FLOWY_WS=ws)
        return subprocess.run([sys.executable, str(self.script), *args], cwd=self.repo, env=env,
                              capture_output=True, text=True, timeout=180)

    def test_run(self):
        with self.subTest("run all"):
            res = self.run_cli("run", "all")
            self.assertEqual(2, res.returncode, res.stderr)
            lines = res.stdout.splitlines()
            self.assertIn("same diff=0.000", lines)
            self.assertIn("page diff=0.000", lines)
            self.assertTrue([l for l in lines if l.startswith("far diff=") and l != "far diff=0.000"], lines)
            self.assertFalse([l for l in lines if l.startswith(("blank", "broken"))], lines)
            blank = [l for l in res.stderr.splitlines() if "blank" in l]
            self.assertTrue([l for l in blank if "same colour" in l], res.stderr)
            broken = [l for l in res.stderr.splitlines() if "broken" in l]
            self.assertTrue([l for l in broken if "3" in l], res.stderr)

        with self.subTest("run same"):
            res = self.run_cli("run", "same")
            self.assertEqual(0, res.returncode, res.stderr)
            self.assertEqual("same diff=0.000\n", res.stdout)
            folder = self.repo / "target" / "visual" / "same"
            self.assertEqual(["actual.png", "diff.png", "reference.png", "side-by-side.png"],
                             sorted(p.name for p in folder.iterdir()))

        with self.subTest("run far"):
            res = self.run_cli("run", "far")
            self.assertEqual(1, res.returncode, res.stderr)
            self.assertTrue(res.stdout.startswith("far diff="), res.stdout)

        with self.subTest("run sparse"):
            res = self.run_cli("run", "sparse")
            self.assertEqual(1, res.returncode, res.stderr)
            self.assertEqual("sparse diff=0.250\n", res.stdout)

        with self.subTest("run all --json --out o"):
            res = self.run_cli("run", "all", "--json", "--out", "o")
            self.assertEqual(2, res.returncode, res.stderr)
            self.assertTrue(res.stdout.startswith('{'), res.stderr)
            data = json.loads(res.stdout)
            self.assertEqual(2, data["exit"])
            by_name = {e["name"]: e for e in data["screens"]}
            self.assertEqual(["same", "far", "blank", "broken", "sparse", "page"], [e["name"] for e in data["screens"]])
            self.assertEqual({"name", "score", "max_score", "side_by_side", "diff"}, set(by_name["sparse"]))
            self.assertEqual(0.25, by_name["sparse"]["score"])
            self.assertEqual(0.05, by_name["sparse"]["max_score"])
            self.assertEqual(0.0, by_name["same"]["score"])
            self.assertEqual(0.05, by_name["far"]["max_score"])
            self.assertGreater(by_name["far"]["score"], 0.05)
            self.assertIsNone(by_name["blank"]["score"])
            self.assertIn("same colour", by_name["blank"]["error"])
            self.assertIn("3", by_name["broken"]["error"])
            self.assertIn("flowy-visual: blank:", res.stderr)
            for name in ("same", "far", "page"):
                folder = self.repo / "o" / name
                self.assertEqual(str(folder / "side-by-side.png"), by_name[name]["side_by_side"])
                self.assertEqual(str(folder / "diff.png"), by_name[name]["diff"])
                self.assertTrue((folder / "diff.png").is_file())

        with self.subTest("run nope"):
            res = self.run_cli("run", "nope")
            self.assertEqual(2, res.returncode)
            self.assertIn("nope", res.stderr)

        with self.subTest("no design section"):
            res = self.run_cli("run", "all", ws="plain")
            self.assertEqual(2, res.returncode)
            self.assertIn("design", res.stderr)

    def test_run_keeps_inputs_and_survives_bad_stderr(self):
        with self.subTest("input inside --out is not deleted"):
            (self.repo / "o" / "same").mkdir(parents=True)
            shutil.copyfile(self.repo / "ref/same.png", self.repo / "o/same/reference.png")
            ws = self.script.parent.parent / "workspaces" / "w" / "flowy.yaml"
            ws.write_text(ws.read_text().replace("ref/same.png", "o/same/reference.png"))
            res = self.run_cli("run", "same", "--out", "o")
            self.assertEqual(2, res.returncode, res.stderr)
            self.assertIn("overwrite", res.stderr)
            self.assertTrue((self.repo / "o/same/reference.png").is_file())
        with self.subTest("non-UTF-8 stderr"):
            ws.write_text(ws.read_text().replace("exit 3;", "printf '\\377' >&2; exit 3;"))
            res = self.run_cli("run", "all", "--out", "p")
            self.assertEqual(2, res.returncode, res.stderr)
            self.assertNotIn("Traceback", res.stderr)


if __name__ == "__main__":
    unittest.main()
