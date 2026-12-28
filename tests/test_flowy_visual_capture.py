"""flowy-visual capture-html and capture-url: the real script driving headless Chromium (stdlib only here)."""
import functools
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.helpers import BIN, ROOT
from tests.test_flowy_visual import png_size

FIXTURES = ROOT / "tests/fixtures/visual"
LIMIT_S = 30


def run(*args, env=None):
    full = dict(os.environ if env is None else env)
    full["no_proxy"] = full["NO_PROXY"] = "127.0.0.1"
    return subprocess.run([sys.executable, str(BIN / "flowy-visual"), *args],
                          capture_output=True, text=True, timeout=60, env=full)


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def timed(self, *args, env=None):
        start = time.monotonic()
        res = run(*args, env=env)
        self.assertLess(time.monotonic() - start, LIMIT_S, res.stderr)
        return res

    def compare(self, a, b, name="a"):
        res = run("compare", str(a), str(b), "--out", str(self.dir / "cmp"), "--name", name)
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout.strip()


class CaptureHtmlTest(Base):
    def cap(self, page, out, *extra, select="#screen", timed=False):
        fn = self.timed if timed else run
        return fn("capture-html", str(FIXTURES / page), "--select", select, "--size", "320x200",
                  "--out", str(out), *extra)

    def test_capture_html(self):
        a1, a2 = self.dir / "a1.png", self.dir / "a2.png"
        with self.subTest("a: twice, same size and pixels"):
            for out in (a1, a2):
                res = self.cap("page.html", out)
                self.assertEqual((res.returncode, res.stderr), (0, ""))
                self.assertEqual(png_size(out), (640, 400))
            self.assertEqual(self.compare(a1, a2), "a diff=0.000")
        with self.subTest("b: scale 1"):
            out = self.dir / "b.png"
            res = self.cap("page.html", out, "--scale", "1")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(png_size(out), (320, 200))
        with self.subTest("c: before changes the page"):
            out = self.dir / "c.png"
            res = self.cap("page.html", out, "--before", "document.getElementById('screen').classList.add('alt')")
            self.assertEqual(res.returncode, 0, res.stderr)
            score = float(self.compare(a1, out).split("diff=")[1])
            self.assertGreater(score, 0.5)
        with self.subTest("d: no charset warns"):
            out = self.dir / "d.png"
            res = self.cap("no-charset.html", out)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(out.is_file())
            self.assertIn("warning", res.stderr)
            self.assertIn("charset", res.stderr)
        with self.subTest("e: one colour"):
            out = self.dir / "e.png"
            res = self.cap("page.html", out, select="#solid", timed=True)
            self.assertEqual(res.returncode, 2)
            self.assertIn(str(out), res.stderr)
            self.assertIn("same colour", res.stderr)
        with self.subTest("f: selector matches nothing"):
            res = self.cap("page.html", self.dir / "f.png", select="#nope", timed=True)
            self.assertEqual(res.returncode, 2)
            self.assertIn("#nope", res.stderr)
        with self.subTest("g: missing file removes the old out"):
            out = self.dir / "g.png"
            out.write_bytes(b"old")
            res = self.cap("gone.html", out)
            self.assertEqual(res.returncode, 2)
            self.assertIn("gone.html", res.stderr)
            self.assertFalse(out.exists())
        with self.subTest("h: before throws"):
            res = self.cap("page.html", self.dir / "h.png", "--before", "throw new Error('boom')")
            self.assertEqual(res.returncode, 2)
            self.assertIn("boom", res.stderr)
        with self.subTest("i: no browser installed"):
            empty = self.dir / "browsers"
            empty.mkdir()
            env = dict(os.environ, PLAYWRIGHT_BROWSERS_PATH=str(empty))
            res = self.timed("capture-html", str(FIXTURES / "page.html"), "--select", "#screen",
                             "--size", "320x200", "--out", str(self.dir / "i.png"), env=env)
            self.assertEqual(res.returncode, 2)
            self.assertIn("flowy-visual setup", res.stderr)


class CaptureDeadlineTest(Base):
    def test_fake_timers_do_not_hang(self):
        stub = "window.setTimeout = () => 0; await new Promise(() => {})"
        res = self.timed("capture-html", str(FIXTURES / "page.html"), "--select", "#screen",
                         "--size", "320x200", "--before", stub, "--out", str(self.dir / "x.png"))
        self.assertEqual(res.returncode, 2, res.stderr)
        self.assertIn("--before", res.stderr)


class CaptureUrlTest(Base):
    def setUp(self):
        super().setUp()
        handler = functools.partial(Quiet, directory=str(FIXTURES))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def cap(self, url, out, select="#screen", timed=False):
        fn = self.timed if timed else run
        return fn("capture-url", url, "--select", select, "--size", "320x200", "--out", str(out))

    def test_capture_url(self):
        with self.subTest("page twice"):
            outs = [self.dir / "a1.png", self.dir / "a2.png"]
            for out in outs:
                res = self.cap(f"{self.base}/page.html", out)
                self.assertEqual((res.returncode, res.stderr), (0, ""))
                self.assertEqual(png_size(out), (640, 400))
            self.assertEqual(self.compare(*outs), "a diff=0.000")
        with self.subTest("no charset warns"):
            out = self.dir / "b.png"
            res = self.cap(f"{self.base}/no-charset.html", out)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(out.is_file())
            self.assertIn("warning", res.stderr)
            self.assertIn("charset", res.stderr)
        with self.subTest("selector matches nothing"):
            res = self.cap(f"{self.base}/page.html", self.dir / "c.png", select="#nope", timed=True)
            self.assertEqual(res.returncode, 2)
            self.assertIn("#nope", res.stderr)
        with self.subTest("unreachable"):
            probe = ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
            port = probe.server_address[1]
            probe.server_close()
            url = f"http://127.0.0.1:{port}/page.html"
            res = self.cap(url, self.dir / "d.png", timed=True)
            self.assertEqual(res.returncode, 2)
            self.assertIn(url, res.stderr)
            self.assertIn("ERR_CONNECTION_REFUSED", res.stderr)


if __name__ == "__main__":
    unittest.main()
