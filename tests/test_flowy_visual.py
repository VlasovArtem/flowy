"""flowy-visual: unit rules and the compare command on real PNGs (stdlib only, no Pillow here)."""
import argparse
import contextlib
import io
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_visual  # noqa: E402

SCRIPT = BIN / "flowy-visual"


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(path, rows, icc=None):
    h, w = len(rows), len(rows[0])
    raw = b"".join(b"\0" + bytes(c for px in row for c in px) for row in rows)
    out = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
    if icc is not None:
        out += _chunk(b"iCCP", b"icc\0\0" + zlib.compress(icc))
    out += _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")
    Path(path).write_bytes(out)


def png_size(path):
    return struct.unpack(">II", Path(path).read_bytes()[16:24])


def read_png(path):
    """Rows of pixel tuples of an 8-bit grey, RGB or RGBA PNG; undoes the five row filters."""
    data = Path(path).read_bytes()
    pos, idat, head = 8, b"", None
    while pos < len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            head = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + n
    w, h, depth, ctype = head[:4]
    assert depth == 8 and ctype in (0, 2, 6), head
    bpp = {0: 1, 2: 3, 6: 4}[ctype]
    raw, stride = zlib.decompress(idat), w * bpp
    prev, rows = bytearray(stride), []
    for y in range(h):
        ft = raw[y * (stride + 1)]
        cur = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a = cur[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if ft == 1:
                cur[i] = (cur[i] + a) & 255
            elif ft == 2:
                cur[i] = (cur[i] + b) & 255
            elif ft == 3:
                cur[i] = (cur[i] + (a + b) // 2) & 255
            elif ft == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                cur[i] = (cur[i] + pred) & 255
        prev = cur
        px = [tuple(cur[x * bpp:x * bpp + bpp]) for x in range(w)]
        if ctype == 0:
            px = [(v[0],) * 3 for v in px]
        rows.append([v[:3] for v in px])
    return rows


BG, MARK = (30, 30, 34), (230, 230, 235)


def marks(moved=(), size=256):
    """size x size image, a 9x9 mark in each 32 px tile; the tiles of `moved` (tx, ty) have it at 20,20."""
    rows = [[BG] * size for _ in range(size)]
    for ty in range(8):
        for tx in range(8):
            off = 20 if (tx, ty) in moved else 2
            for y in range(ty * 32 + off, min(ty * 32 + off + 9, size)):
                for x in range(tx * 32 + off, min(tx * 32 + off + 9, size)):
                    rows[y][x] = MARK
    return rows


QUARTER = {(tx, ty) for tx in (0, 2, 4, 6) for ty in (0, 2, 4, 6)}


def shift_rows(rows, dx, dy, fill=(255, 0, 0)):
    h, w = len(rows), len(rows[0])
    return [[rows[y - dy][x - dx] if 0 <= y - dy < h and 0 <= x - dx < w else fill for x in range(w)]
            for y in range(h)]


def flat_rows(w, h, colour, boxes=(), mark=MARK):
    """w x h image of one colour; boxes: (x, y, w, h, colour) fills."""
    rows = [[colour] * w for _ in range(h)]
    for bx, by, bw, bh, c in boxes:
        for y in range(by, by + bh):
            for x in range(bx, bx + bw):
                rows[y][x] = c
    return rows


def _s15(v):
    return struct.pack(">i", int(round(v * 65536)))


def _pad(b):
    return b + b"\0" * (-len(b) % 4)


def swapped_icc():
    def xyz(x, y, z):
        return b"XYZ \0\0\0\0" + _s15(x) + _s15(y) + _s15(z)

    text = b"swapped"
    desc = b"desc\0\0\0\0" + struct.pack(">I", len(text) + 1) + text + b"\0" + b"\0" * 8 + b"\0" * 3 + b"\0" * 67
    cprt = b"text\0\0\0\0" + b"none\0"
    curv = b"curv\0\0\0\0" + struct.pack(">IH", 1, 0x0233)
    tags = [(b"desc", desc), (b"cprt", cprt), (b"wtpt", xyz(0.9642, 1.0, 0.8249)),
            (b"rXYZ", xyz(0.3851, 0.7169, 0.0971)), (b"gXYZ", xyz(0.4361, 0.2225, 0.0139)),
            (b"bXYZ", xyz(0.1431, 0.0606, 0.7141)), (b"rTRC", curv), (b"gTRC", curv), (b"bTRC", curv)]
    offset = 128 + 4 + 12 * len(tags)
    table, body = struct.pack(">I", len(tags)), b""
    for sig, data in tags:
        table += sig + struct.pack(">II", offset + len(body), len(data))
        body += _pad(data)
    header = bytearray(128)
    header[8:12] = struct.pack(">I", 0x02100000)
    header[12:16], header[16:20], header[20:24] = b"mntr", b"RGB ", b"XYZ "
    header[36:40] = b"acsp"
    header[68:80] = _s15(0.9642) + _s15(1.0) + _s15(0.8249)
    out = bytes(header) + table + body
    return struct.pack(">I", len(out)) + out[4:]


def base_rows(w=10, h=10, edit=None):
    rows = [[((x * 10) % 256, (y * 10) % 256, 50) for x in range(w)] for y in range(h)]
    for (x, y), px in (edit or {}).items():
        rows[y][x] = px
    return rows


def shifted(rows, n, delta):
    """Copy of rows with the first n pixels (row-major) changed by delta per channel."""
    out = [list(r) for r in rows]
    w = len(rows[0])
    for i in range(n):
        y, x = divmod(i, w)
        out[y][x] = tuple(c + d for c, d in zip(out[y][x], delta))
    return out


class VisualUnitTest(unittest.TestCase):
    def test_name_and_score_line(self):
        self.assertEqual(flowy_visual.screen_name("ref/work.png", None), "work")
        self.assertEqual(flowy_visual.screen_name("a/b.PNG", None), "b")
        self.assertEqual(flowy_visual.screen_name("ref/work.png", "x"), "x")
        self.assertEqual(flowy_visual.score_line("work", 0.0), "work diff=0.000")
        self.assertEqual(flowy_visual.score_line("work", 0.25), "work diff=0.250")
        self.assertEqual(flowy_visual.score_line("work", 0.0004), "work diff=0.000")

    def test_verdict(self):
        for score, limit, want in ((0.25, 0.25, 0), (0.2501, 0.25, 1), (0.0004, 0.0, 1), (0.9, None, 0)):
            with self.subTest(score=score, limit=limit):
                self.assertEqual(flowy_visual.verdict(score, limit), want)

    def test_single_colour(self):
        self.assertIs(flowy_visual.single_colour(((7, 7), (8, 8), (9, 9))), True)
        self.assertIs(flowy_visual.single_colour(((7, 7), (8, 9), (9, 9))), False)

    def test_tile_spans(self):
        cases = {10: [(0, 10)], 32: [(0, 32)], 64: [(0, 32), (32, 64)], 70: [(0, 32), (32, 70)],
                 72: [(0, 32), (32, 64), (64, 72)], 100: [(0, 32), (32, 64), (64, 100)]}
        for length, want in cases.items():
            with self.subTest(length=length):
                self.assertEqual(flowy_visual.tile_spans(length), want)

    def test_missing_pillow(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            err = io.StringIO()
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(Path(tmp) / "xdg")}), \
                    patch.object(flowy_visual, "_has", return_value=False), \
                    contextlib.redirect_stderr(err):
                os.environ.pop("FLOWY_VISUAL_REEXEC", None)
                (Path(tmp) / "xdg").mkdir()
                code = flowy_visual.main(["compare", "a.png", "b.png", "--out", str(out)])
            self.assertEqual(code, 2)
            self.assertIn("flowy-visual setup", err.getvalue())
            self.assertEqual(list(out.glob("*")) if out.exists() else [], [])

    def test_reexec_into_venv(self):
        class Exec(BaseException):
            pass

        with tempfile.TemporaryDirectory() as tmp:
            xdg = Path(tmp) / "xdg"
            venv_python = xdg / "flowy" / "visual-venv" / "bin" / "python"
            venv_python.parent.mkdir(parents=True)
            venv_python.write_text("")
            argv = ["compare", "a.png", "b.png", "--out", str(Path(tmp) / "out")]
            script = "/x/flowy-visual"
            seen = {}

            def fake_exec(path, args):
                seen["env"] = os.environ.get("FLOWY_VISUAL_REEXEC")
                raise Exec()

            with patch.dict(os.environ, {"XDG_DATA_HOME": str(xdg)}), \
                    patch.object(flowy_visual, "_has", return_value=False), \
                    patch("subprocess.run", return_value=MagicMock(returncode=0)), \
                    patch("os.execv", side_effect=fake_exec) as execv, \
                    contextlib.redirect_stderr(io.StringIO()):
                os.environ.pop("FLOWY_VISUAL_REEXEC", None)
                with self.assertRaises(Exec):
                    flowy_visual.main(argv, script)
                execv.assert_called_once_with(str(venv_python), [str(venv_python), script, *argv])
                self.assertEqual(seen["env"], "1")

            err = io.StringIO()
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(xdg), "FLOWY_VISUAL_REEXEC": "1"}), \
                    patch.object(flowy_visual, "_has", return_value=False), \
                    patch("subprocess.run", return_value=MagicMock(returncode=0)), \
                    patch("os.execv", side_effect=fake_exec) as execv, \
                    contextlib.redirect_stderr(err):
                code = flowy_visual.main(argv, script)
            execv.assert_not_called()
            self.assertEqual(code, 2)
            self.assertIn("flowy-visual setup", err.getvalue())

    def test_setup_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            venv = Path(tmp) / "flowy" / "visual-venv"
            with patch.dict(os.environ, {"XDG_DATA_HOME": tmp}):
                with patch("subprocess.run", return_value=MagicMock(returncode=0)) as run, \
                        contextlib.redirect_stdout(io.StringIO()) as out:
                    code = flowy_visual.main(["setup"])
                cmds = [[str(a) for a in c.args[0]] for c in run.call_args_list]
                self.assertEqual(code, 0)
                self.assertEqual(len(cmds), 3)
                self.assertEqual(cmds[0], [sys.executable, "-m", "venv", str(venv)])
                self.assertEqual(cmds[1][:2], [str(venv / "bin" / "pip"), "install"])
                self.assertIn("pillow", cmds[1])
                self.assertIn("playwright", cmds[1])
                self.assertEqual(cmds[2], [str(venv / "bin" / "python"), "-m", "playwright", "install", "chromium"])
                self.assertIn("visual venv ready", out.getvalue())

                def fail_pip(cmd, *a, **kw):
                    if str(cmd[0]).endswith("pip"):
                        raise subprocess.CalledProcessError(1, cmd)
                    return MagicMock(returncode=0)

                err = io.StringIO()
                with patch("subprocess.run", side_effect=fail_pip) as run, contextlib.redirect_stderr(err):
                    code = flowy_visual.main(["setup"])
                cmds = [[str(a) for a in c.args[0]] for c in run.call_args_list]
                self.assertEqual(code, 2)
                self.assertEqual(len(cmds), 2)
                self.assertFalse(any("chromium" in c for cmd in cmds for c in cmd))
                self.assertIn(str(venv / "bin" / "pip"), err.getvalue())

    def test_parse_size_and_scale(self):
        self.assertEqual(flowy_visual.parse_size("1100x720"), (1100, 720))
        for bad in ("1100", "0x5", "10x-1", "ax3", "10x10x1"):
            with self.subTest(bad), self.assertRaises(argparse.ArgumentTypeError):
                flowy_visual.parse_size(bad)
        self.assertEqual(flowy_visual.parse_scale("2"), 2)
        for bad in ("0", "-1", "x", "1.5"):
            with self.subTest(scale=bad), self.assertRaises(argparse.ArgumentTypeError):
                flowy_visual.parse_scale(bad)

    def test_declares_charset(self):
        cases = [
            (b'<meta charset="utf-8">', "", True),
            (b'<META http-equiv="Content-Type" content="text/html; charset=utf-8">', "", True),
            (b"\xef\xbb\xbf<html>", "", True),
            (b"<html>", "text/html; charset=utf-8", True),
            (b"<html>", "text/html", False),
            (b" " * 1024 + b'<meta charset="utf-8">', "", False),
            (b"<!-- <meta charset=utf-8> --><html>", "", False),
            (b"<!-- x --><meta charset=utf-8>", "", True),
        ]
        for head, ctype, want in cases:
            with self.subTest(head=head[:30], ctype=ctype):
                self.assertIs(flowy_visual.declares_charset(head, ctype), want)

    def test_capture_html_keeps_source_as_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "mockup.html"
            src.write_text("<html></html>")
            for out in (src, Path(tmp) / "." / "mockup.html"):
                with self.subTest(out=str(out)), self.assertRaises(flowy_visual.VisualError):
                    flowy_visual.capture_html(str(src), str(out), select="#s", size=(10, 10))
                self.assertEqual(src.read_text(), "<html></html>")

    def test_missing_playwright(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.png"
            err = io.StringIO()
            (Path(tmp) / "xdg").mkdir()
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(Path(tmp) / "xdg")}), \
                    patch.object(flowy_visual, "_has", lambda m: m == "PIL"), \
                    contextlib.redirect_stderr(err):
                os.environ.pop("FLOWY_VISUAL_REEXEC", None)
                code = flowy_visual.main(["capture-html", "p.html", "--select", "#s", "--size", "10x10",
                                          "--out", str(out)])
            self.assertEqual(code, 2)
            self.assertIn("playwright", err.getvalue())
            self.assertIn("flowy-visual setup", err.getvalue())
            self.assertFalse(out.exists())

    def test_screen_sources(self):
        root = Path("/repo")
        section = {"reference": {"html": "d/d.html"}, "size": "100x80",
                   "screens": {"work": {"reference": {"select": "#a", "before": "go()"},
                                        "app": {"url": "http://x/", "select": "#c", "before": "z()"}}}}
        got = flowy_visual.screen_sources(section, "work", root)
        self.assertEqual(("html", root / "d/d.html", "#a", "go()"), got["reference"])
        self.assertEqual(("url", "http://x/", "#c", "z()"), got["app"])
        self.assertEqual((100, 80), got["size"])
        self.assertTrue(flowy_visual.needs_browser(got))

        section = {"reference": {"pngs": "ref"}, "screens": {"work": {"app": "cap.sh {out}"}}}
        got = flowy_visual.screen_sources(section, "work", root)
        self.assertEqual(("png", root / "ref/work.png"), got["reference"])
        self.assertEqual(("command", "cap.sh {out}"), got["app"])
        self.assertIsNone(got["size"])
        self.assertFalse(flowy_visual.needs_browser(got))

        section = {"reference": {"html": "d.html"}, "size": "100x80",
                   "screens": {"work": {"reference": {"png": "x.png"}, "size": "20x30",
                                        "app": {"html": "p.html", "select": "#s"}}}}
        got = flowy_visual.screen_sources(section, "work", root)
        self.assertEqual(("png", root / "x.png"), got["reference"])
        self.assertEqual(("html", root / "p.html", "#s", None), got["app"])
        self.assertEqual((20, 30), got["size"], "the screen size wins")
        self.assertTrue(flowy_visual.needs_browser(got))

        section = {"reference": {"html": "d.html"}, "screens": {"work": {}, "list": {}}}
        self.assertEqual(["work", "list"], flowy_visual.select_screens(section, "all"))
        self.assertEqual(["work"], flowy_visual.select_screens(section, "work"))
        with self.assertRaises(flowy_visual.VisualError) as ctx:
            flowy_visual.select_screens(section, "nope")
        for word in ("nope", "work", "list"):
            self.assertIn(word, str(ctx.exception))

    def test_run_screens(self):
        scores = {"a": 0.01, "b": 0.05, "c": 0.06}

        def one(name):
            return scores[name], f"{name}/side-by-side.png", f"{name}/diff.png"

        def screens(*names):
            return {"reference": {"html": "d.html"}, "max_score": 0.05, "screens": {n: {} for n in names}}

        entries, code = flowy_visual.run_screens(["a", "b"], screens("a", "b"), one)
        self.assertEqual(0, code, "below and equal to max_score pass")
        self.assertEqual({"name": "b", "score": 0.05, "max_score": 0.05,
                          "side_by_side": "b/side-by-side.png", "diff": "b/diff.png"}, entries[1])
        entries, code = flowy_visual.run_screens(["a", "c"], screens("a", "c"), one)
        self.assertEqual(1, code)
        self.assertEqual([0.01, 0.06], [e["score"] for e in entries])
        section = screens("c")
        del section["max_score"]
        entries, code = flowy_visual.run_screens(["c"], section, one)
        self.assertEqual((0, None), (code, entries[0]["max_score"]))

        message = "x/actual.png: every pixel has the same colour"

        def failing(name):
            if name == "b":
                raise flowy_visual.VisualError(message)
            return one(name)

        entries, code = flowy_visual.run_screens(["a", "b", "a"], screens("a", "b"), failing)
        self.assertEqual(2, code)
        self.assertEqual(["a", "b", "a"], [e["name"] for e in entries])
        self.assertIsNone(entries[1]["score"])
        self.assertIsNone(entries[1]["side_by_side"])
        self.assertEqual(message, entries[1]["error"])
        self.assertNotIn("error", entries[0])
        entries, code = flowy_visual.run_screens(["c", "b"], screens("b", "c"), failing)
        self.assertEqual(2, code, "a failed capture outranks a score above max_score")
        self.assertEqual(0.06, entries[0]["score"])


class CompareTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def run_compare(self, ref, act, *extra, out="out"):
        return subprocess.run([sys.executable, str(SCRIPT), "compare", str(ref), str(act), "--out",
                               str(self.dir / out), *extra], capture_output=True, text=True, timeout=120)

    def pair(self, ref_rows, act_rows, icc_act=None):
        ref, act = self.dir / "ref.png", self.dir / "act.png"
        png(ref, ref_rows)
        png(act, act_rows, icc=icc_act)
        return ref, act

    def score(self, ref_rows, act_rows, *extra, out="out"):
        ref, act = self.pair(ref_rows, act_rows)
        done = self.run_compare(ref, act, *extra, out=out)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def test_tile_scores(self):
        ref_rows = marks()
        with self.subTest("identical"):
            self.assertEqual(self.score(ref_rows, marks()), "ref diff=0.000")
        for label, size, dx, dy in (("4,4", 256, 4, 4), ("-4,-4", 256, -4, -4), ("3,-2", 256, 3, -2),
                                    ("partial tile 250 px", 250, 4, -3)):
            with self.subTest(shift=label):
                base = marks(size=size)
                self.assertEqual(self.score(base, shift_rows(base, dx, dy)), "ref diff=0.000")
        with self.subTest("shift by 12 px"):
            out = self.score(ref_rows, shift_rows(ref_rows, 12, 0))
            self.assertNotEqual(out, "ref diff=0.000")
        moved = marks(QUARTER)
        with self.subTest("quarter of the tiles"):
            self.assertEqual(self.score(ref_rows, moved), "ref diff=0.250")
        with self.subTest("pixels metric on the same pair"):
            out = self.score(ref_rows, moved, "--metric", "pixels", out="px")
            self.assertLess(float(out.split("diff=")[1]), 0.05)
        left_marks = [(2, 2, 9, 9, MARK), (2, 34, 9, 9, MARK)]
        with self.subTest("flat tiles, same colour"):
            a = flat_rows(128, 64, (30, 30, 30), left_marks)
            self.assertEqual(self.score(a, flat_rows(128, 64, (30, 30, 30), left_marks)), "ref diff=0.000")
        with self.subTest("flat tile light against dark"):
            a = flat_rows(128, 64, (30, 30, 30), left_marks + [(64, 0, 32, 32, (240, 240, 240))])
            b = flat_rows(128, 64, (30, 30, 30), left_marks + [(64, 0, 32, 32, (32, 32, 32))])
            self.assertEqual(self.score(a, b), "ref diff=0.333")
        with self.subTest("small flat difference is not shifted away"):
            a = flat_rows(128, 64, (30, 30, 30), [(2, 2, 9, 9, MARK)])
            b = flat_rows(128, 64, (30, 30, 30), [(2, 2, 9, 9, MARK), (64, 0, 32, 32, (40, 40, 40))])
            self.assertEqual(self.score(a, b), "ref diff=0.500")
        with self.subTest("tint of 3 levels, matching content tile"):
            a = flat_rows(128, 64, (30, 30, 30), [(2, 2, 9, 9, MARK)])
            b = flat_rows(128, 64, (33, 33, 33), [(2, 2, 9, 9, MARK)])
            self.assertEqual(self.score(a, b), "ref diff=0.000")
        with self.subTest("tint of 3 levels, differing content tile"):
            a = flat_rows(128, 64, (30, 30, 30), [(2, 2, 9, 9, MARK)])
            b = flat_rows(128, 64, (33, 33, 33), [(20, 20, 9, 9, MARK)])
            self.assertEqual(self.score(a, b), "ref diff=1.000")
        with self.subTest("no content tile"):
            a = flat_rows(128, 64, (30, 30, 30), [(64, 0, 64, 64, (200, 200, 200))])
            self.assertEqual(self.score(a, flat_rows(128, 64, (30, 30, 30), [(64, 0, 64, 64, (200, 200, 200))])),
                             "ref diff=0.000")

    def test_tile_errors(self):
        ref, act = self.pair(marks(), marks(QUARTER))
        with self.subTest("max equal passes"):
            done = self.run_compare(ref, act, "--max", "0.25")
            self.assertEqual((done.returncode, done.stdout.strip()), (0, "ref diff=0.250"), done.stderr)
        with self.subTest("max below fails"):
            self.assertEqual(self.run_compare(ref, act, "--max", "0.249").returncode, 1)
        with self.subTest("different sizes"):
            ref2, act2 = self.pair(marks(), marks(size=250))
            done = self.run_compare(ref2, act2)
            self.assertEqual(done.returncode, 2)
            self.assertIn("256x256", done.stderr)
            self.assertIn("250x250", done.stderr)
        with self.subTest("one-colour actual"):
            ref2, act2 = self.pair(marks(), [[(9, 9, 9)] * 256 for _ in range(256)])
            done = self.run_compare(ref2, act2)
            self.assertEqual(done.returncode, 2)
            self.assertIn(str(act2), done.stderr)
        with self.subTest("unknown metric"):
            done = self.run_compare(ref, act, "--metric", "nope", out="bad")
            self.assertEqual(done.returncode, 2)
            self.assertIn("tiles", done.stderr)
            self.assertIn("pixels", done.stderr)
            self.assertFalse((self.dir / "bad").exists() and list((self.dir / "bad").iterdir()))

    def test_tile_diff_image(self):
        red = (255, 0, 0)
        ref, act = self.pair(marks(), marks(QUARTER))
        with self.subTest("tiles"):
            done = self.run_compare(ref, act, out="t")
            self.assertEqual(done.returncode, 0, done.stderr)
            path = self.dir / "t" / "diff.png"
            self.assertEqual(png_size(path), (256, 256))
            img = read_png(path)
            self.assertEqual(img[0][0], red)
            self.assertEqual(img[0][31], red)
            self.assertEqual(img[31][0], red)
            self.assertEqual(img[16][0], red)
            self.assertNotEqual(img[16][16], red)
            self.assertNotEqual(img[24][24], red)
            matching = [img[y][x] for y in range(0, 32) for x in range(32, 64)]
            self.assertNotIn(red, matching)
        with self.subTest("identical"):
            ref2, act2 = self.pair(marks(), marks())
            done = self.run_compare(ref2, act2, out="same")
            self.assertEqual(done.returncode, 0, done.stderr)
            img = read_png(self.dir / "same" / "diff.png")
            self.assertEqual(png_size(self.dir / "same" / "diff.png"), (256, 256))
            self.assertFalse(any(px == red for row in img for px in row))
        with self.subTest("pixels"):
            ref, act = self.pair(marks(), marks(QUARTER))
            done = self.run_compare(ref, act, "--metric", "pixels", out="p")
            self.assertEqual(done.returncode, 0, done.stderr)
            img = read_png(self.dir / "p" / "diff.png")
            self.assertEqual(img[5][5], red)
            self.assertEqual(img[24][24], red)

    def test_scores(self):
        base = base_rows()
        cases = (
            ("identical", base, base, "ref diff=0.000"),
            ("quarter", base, shifted(base, 25, (100, 0, 0)), "ref diff=0.250"),
            ("all channels by 16", base, shifted(base, 25, (16, 16, 16)), "ref diff=0.000"),
            ("one channel by 17", base, shifted(base, 25, (0, 17, 0)), "ref diff=0.250"),
        )
        for label, ref_rows, act_rows, want in cases:
            with self.subTest(label):
                ref, act = self.pair(ref_rows, act_rows)
                done = self.run_compare(ref, act, "--metric", "pixels")
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(done.stdout.strip(), want)
        with self.subTest("same pair twice"):
            ref, act = self.pair(base, shifted(base, 25, (100, 0, 0)))
            first = self.run_compare(ref, act, "--metric", "pixels", out="o1")
            second = self.run_compare(ref, act, "--metric", "pixels", out="o2")
            self.assertEqual((first.returncode, second.returncode), (0, 0), first.stderr + second.stderr)
            self.assertEqual(first.stdout.strip(), "ref diff=0.250")
            self.assertEqual(first.stdout, second.stdout)
            self.assertEqual((self.dir / "o1" / "diff.png").read_bytes(), (self.dir / "o2" / "diff.png").read_bytes())
        with self.subTest("name"):
            ref, act = self.pair(base, base)
            done = self.run_compare(ref, act, "--name", "work", "--metric", "pixels")
            self.assertEqual(done.stdout.strip(), "work diff=0.000")
        with self.subTest("icc profile converted to sRGB"):
            green = [[(0, 255, 0)] * 5 + [(0, 0, 255)] * 5 for _ in range(10)]
            red = [[(255, 0, 0)] * 5 + [(0, 0, 255)] * 5 for _ in range(10)]
            ref, act = self.pair(red, green, icc_act=swapped_icc())
            done = self.run_compare(ref, act, "--metric", "pixels")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(done.stdout.strip(), "ref diff=0.000")
        with self.subTest("output sizes"):
            ref, act = self.pair(base, shifted(base, 25, (100, 0, 0)))
            done = self.run_compare(ref, act, "--metric", "pixels", out="sizes")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(done.stdout.strip(), "ref diff=0.250")
            self.assertEqual(png_size(self.dir / "sizes" / "diff.png"), (10, 10))
            self.assertEqual(png_size(self.dir / "sizes" / "side-by-side.png"), (28, 10))

    def test_errors(self):
        base = base_rows()
        quarter = shifted(base, 25, (100, 0, 0))
        with self.subTest("max equal passes"):
            ref, act = self.pair(base, quarter)
            self.assertEqual(self.run_compare(ref, act, "--max", "0.25", "--metric", "pixels").returncode, 0)
        with self.subTest("max below fails"):
            ref, act = self.pair(base, quarter)
            self.assertEqual(self.run_compare(ref, act, "--max", "0.249", "--metric", "pixels").returncode, 1)
        with self.subTest("unrounded score against max 0"):
            big = base_rows(100, 100)
            ref, act = self.pair(big, shifted(big, 4, (100, 0, 0)))
            done = self.run_compare(ref, act, "--max", "0", "--metric", "pixels")
            self.assertEqual(done.returncode, 1)
            self.assertEqual(done.stdout.strip(), "ref diff=0.000")
        with self.subTest("different sizes"):
            ref, act = self.pair(base, base_rows(12, 10))
            done = self.run_compare(ref, act, "--metric", "pixels")
            self.assertEqual(done.returncode, 2)
            self.assertIn("10x10", done.stderr)
            self.assertIn("12x10", done.stderr)
        with self.subTest("missing file"):
            ref, _ = self.pair(base, base)
            missing = self.dir / "nope.png"
            done = self.run_compare(ref, missing, "--metric", "pixels")
            self.assertEqual(done.returncode, 2)
            self.assertIn(str(missing), done.stderr)
            self.assertNotIn("Traceback", done.stderr)
        with self.subTest("not an image"):
            ref, _ = self.pair(base, base)
            bad = self.dir / "x.png"
            bad.write_text("not a png")
            done = self.run_compare(ref, bad, "--metric", "pixels")
            self.assertEqual(done.returncode, 2)
            self.assertIn(str(bad), done.stderr)
            self.assertNotIn("Traceback", done.stderr)
        flat = [[(9, 9, 9)] * 10 for _ in range(10)]
        with self.subTest("one-colour reference"):
            ref, act = self.pair(flat, base)
            done = self.run_compare(ref, act, "--metric", "pixels")
            self.assertEqual(done.returncode, 2)
            self.assertIn(str(ref), done.stderr)
        with self.subTest("one-colour actual"):
            ref, act = self.pair(base, flat)
            done = self.run_compare(ref, act, "--metric", "pixels")
            self.assertEqual(done.returncode, 2)
            self.assertIn(str(act), done.stderr)


if __name__ == "__main__":
    unittest.main()
