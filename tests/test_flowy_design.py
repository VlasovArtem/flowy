"""The workspace `design` section: validation and accessors (stdlib only, nothing is spawned)."""
import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_design  # noqa: E402


def html_section():
    return {
        "reference": {"html": "docs/design.html"}, "size": "100x80", "paths": ["ui/**"],
        "max_score": 0.05, "out": "target/visual/{screen}",
        "screens": {
            "work": {"reference": {"select": "#a", "before": "go()"}, "app": "scripts/cap.sh work {out}"},
            "list": {"reference": {"select": "#b"}, "app": {"url": "http://localhost:1/", "select": "#b", "before": "x()"}},
            "page": {"reference": {"select": "#c"}, "app": {"html": "p.html", "select": "#c"},
                     "size": "20x30", "max_score": 0.1},
        },
    }


def pngs_section():
    return {
        "reference": {"pngs": "docs/ref"},
        "screens": {"work": {"app": "scripts/cap.sh {out}"},
                    "other": {"reference": {"png": "x.png"}, "app": "scripts/cap.sh {out}", "max_score": 0}},
    }


def edit(fn):
    def apply(section):
        fn(section)
        return section
    return apply


def drop(section, *path):
    for key in path[:-1]:
        section = section[key]
    del section[path[-1]]


def put(section, value, *path):
    for key in path[:-1]:
        section = section[key]
    section[path[-1]] = value


def rename(section, old, new):
    screens = section["screens"]
    section["screens"] = {(new if k == old else k): v for k, v in screens.items()}


CHANGES = [
    ("no reference under html", html_section, lambda s: drop(s, "screens", "work", "reference"),
     "design.screens.work.reference: missing"),
    ("no app", html_section, lambda s: drop(s, "screens", "work", "app"), "design.screens.work.app: missing"),
    ("command without {out}", html_section, lambda s: put(s, "scripts/cap.sh", "screens", "work", "app"),
     "design.screens.work.app"),
    ("size 0x5", html_section, lambda s: put(s, "0x5", "size"), "design.size"),
    ("size 11x", html_section, lambda s: put(s, "11x", "size"), "design.size"),
    ("size -1x2", html_section, lambda s: put(s, "-1x2", "size"), "design.size"),
    ("screen size ax3", html_section, lambda s: put(s, "ax3", "screens", "work", "size"),
     "design.screens.work.size"),
    ("max_score 1.5", html_section, lambda s: put(s, 1.5, "max_score"), "design.max_score"),
    ("max_score -0.1", html_section, lambda s: put(s, -0.1, "max_score"), "design.max_score"),
    ("max_score string", html_section, lambda s: put(s, "0.1", "max_score"), "design.max_score"),
    ("max_score bool", html_section, lambda s: put(s, True, "max_score"), "design.max_score"),
    ("screen max_score 2", html_section, lambda s: put(s, 2, "screens", "page", "max_score"),
     "design.screens.page.max_score"),
    ("unknown top key", html_section, lambda s: put(s, 1, "colour"), "design.colour: unknown key"),
    ("unknown reference key", html_section, lambda s: put(s, "x", "reference", "file"),
     "design.reference.file: unknown key"),
    ("unknown screen key", html_section, lambda s: put(s, 1, "screens", "work", "color"),
     "design.screens.work.color: unknown key"),
    ("unknown screen reference key", html_section, lambda s: put(s, 1, "screens", "work", "reference", "x"),
     "design.screens.work.reference.x: unknown key"),
    ("unknown app key", html_section, lambda s: put(s, 1, "screens", "list", "app", "port"),
     "design.screens.list.app.port: unknown key"),
    ("html and pngs", html_section, lambda s: put(s, "r", "reference", "pngs"), "design.reference"),
    ("no top reference", html_section, lambda s: drop(s, "reference"), "design.reference: missing"),
    ("no screens", html_section, lambda s: drop(s, "screens"), "design.screens: missing"),
    ("screens not a mapping", html_section, lambda s: put(s, ["a"], "screens"), "design.screens"),
    ("screen named all", html_section, lambda s: rename(s, "work", "all"), "design.screens.all"),
    ("app mapping with url and html", html_section, lambda s: put(s, "p.html", "screens", "list", "app", "html"),
     "design.screens.list.app"),
    ("app mapping without select", html_section, lambda s: drop(s, "screens", "list", "app", "select"),
     "design.screens.list.app.select: missing"),
    ("app of another type", html_section, lambda s: put(s, 3, "screens", "work", "app"),
     "design.screens.work.app"),
    ("select needs reference.html", pngs_section, lambda s: put(s, {"select": "#a"}, "screens", "work", "reference"),
     "design.screens.work.reference.select"),
    ("select and png", html_section, lambda s: put(s, "x.png", "screens", "work", "reference", "png"),
     "design.screens.work.reference"),
    ("before without select", pngs_section, lambda s: put(s, {"png": "x.png", "before": "go()"}, "screens", "work", "reference"),
     "design.screens.work.reference.before"),
    ("empty html", html_section, lambda s: put(s, "", "reference", "html"), "design.reference.html"),
    ("paths not a list", html_section, lambda s: put(s, "ui/**", "paths"), "design.paths"),
    ("out without {screen}", html_section, lambda s: put(s, "target/visual", "out"), "design.out"),
    ("capture without a size", html_section,
     lambda s: (drop(s, "size"), put(s, "5x5", "screens", "list", "size")), "design.screens.work.size: missing"),
]


class DesignTest(unittest.TestCase):
    def test_problems(self):
        self.assertEqual([], flowy_design.problems(html_section()))
        self.assertEqual([], flowy_design.problems(pngs_section()))
        self.assertEqual([], flowy_design.problems(None))
        self.assertEqual(["design: must be a mapping"], flowy_design.problems(["x"]))
        for label, make, change, prefix in CHANGES:
            with self.subTest(label):
                section = make()
                change(section)
                found = flowy_design.problems(section)
                self.assertEqual(1, len(found), found)
                self.assertTrue(found[0].startswith(prefix), found)
                self.assertTrue(found[0].startswith("design."), found)

    def test_accessors(self):
        section = {"reference": {"html": "d.html"}, "screens": {"work": {}}}
        with tempfile.TemporaryDirectory() as d:
            ws = Path(d)
            with patch.object(flowy_design.flowy_links, "load_yaml_json", return_value={"design": section}) as load:
                self.assertIsNone(flowy_design.load(ws), "no flowy.yaml")
                load.assert_not_called()
                (ws / "flowy.yaml").write_text("repo: x\n")
                self.assertEqual(section, flowy_design.load(ws))
                load.assert_called_once_with(ws / "flowy.yaml")
            with patch.object(flowy_design.flowy_links, "load_yaml_json", return_value={"repo": "x"}):
                self.assertIsNone(flowy_design.load(ws))
        self.assertFalse(flowy_design.enabled(None))
        self.assertFalse(flowy_design.enabled({}))
        self.assertTrue(flowy_design.enabled(section))

        full = html_section()
        self.assertEqual(["work", "list", "page"], flowy_design.screen_names(full))
        self.assertEqual([], flowy_design.screen_names(None))
        self.assertEqual([], flowy_design.screen_names({"screens": ["a"]}))
        self.assertEqual(0.1, flowy_design.max_score(full, "page"))
        self.assertEqual(0.05, flowy_design.max_score(full, "work"))
        self.assertEqual(0, flowy_design.max_score(pngs_section(), "other"))
        self.assertIsNone(flowy_design.max_score(pngs_section(), "work"))
        bad = copy.deepcopy(full)
        bad["max_score"] = True
        self.assertIsNone(flowy_design.max_score(bad, "work"))

        for value, want in (({}, []), ({"screens": "none"}, []), ({"screens": "a, b"}, ["a", "b"]),
                            ({"screens": "[a, b]"}, ["a", "b"]), ({"screens": "['a', \"b\"]"}, ["a", "b"]),
                            ({"screens": ["a", "b"]}, ["a", "b"]), ({"screens": ["a", "", "none"]}, ["a"])):
            with self.subTest(value):
                self.assertEqual(want, flowy_design.screens_of(value))


if __name__ == "__main__":
    unittest.main()
