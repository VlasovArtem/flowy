"""Tests for adapters/agents/openai-run.py against a local stand-in for the Responses API."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from tests.helpers import ROOT, write

SCRIPT = ROOT / "adapters" / "agents" / "openai-run.py"


class OpenAiRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.task = self.base / "features" / "feat-1" / "tasks" / "1"
        write(self.task, "0_plan.md", "TASK_PLAN_BODY\n")

        self.git("init", "-q")
        self.commit("base.txt")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.sha1 = self.commit("first.txt")
        self.commit("second.txt")

        requests = self.requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                body = json.dumps({"output_text": "REVIEW OK", "usage": {}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_address[1]}/v1/responses"

    def git(self, *args):
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                           cwd=self.repo, env=env, check=True, capture_output=True, text=True)
        return r.stdout.strip()

    def commit(self, name):
        write(self.repo, name, f"content of {name}\n")
        self.git("add", name)
        self.git("commit", "-q", "-m", name)
        return self.git("rev-parse", "HEAD")

    def run_adapter(self, out, *lines):
        brief = write(self.base, "brief.md", "\n".join(["Review the change.", f"OUTPUT: {out}", *lines]) + "\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith("FLOWY_")}
        env.update(FLOWY_OPENAI_URL=self.url, OPENAI_API_KEY="test-key", FLOWY_TASK_DIR=str(self.task),
                   FLOWY_BASE="main", no_proxy="127.0.0.1", NO_PROXY="127.0.0.1")
        return subprocess.run([sys.executable, str(SCRIPT), "--brief", str(brief), "--model", "test-model"],
                              cwd=self.repo, env=env, capture_output=True, text=True, timeout=60)

    def test_range_and_accepted_lines(self):
        accepted = write(self.base, "accepted.md", "F1 | major | ACCEPTED_FINDING_BODY\n")
        out = self.base / "out" / "findings.md"
        rng = f"{self.sha1}..HEAD"

        r = self.run_adapter(out, f"RANGE: {rng}", f"ACCEPTED: {accepted}")

        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.requests), 1)
        text = self.requests[0]["input"]
        self.assertIn(f"===== DIFF {rng} =====", text)
        diff = text.split(f"===== DIFF {rng} =====", 1)[1]
        self.assertIn("second.txt", diff)
        self.assertNotIn("first.txt", diff)
        self.assertIn("===== ACCEPTED FINDINGS =====\nF1 | major | ACCEPTED_FINDING_BODY", text)
        self.assertEqual(out.read_text(), "REVIEW OK\n")

    def test_bad_range_fails(self):
        empty = write(self.base, "empty.md", "")
        cases = {
            "option-like range": "RANGE: -x",
            "unknown ref": "RANGE: nosuch..HEAD",
            "empty diff": "RANGE: HEAD..HEAD",
            "accepted missing": f"ACCEPTED: {self.base / 'nosuch.md'}",
            "accepted empty": f"ACCEPTED: {empty}",
        }
        for n, (name, line) in enumerate(cases.items()):
            with self.subTest(case=name):
                out = self.base / f"out-{n}.md"
                r = self.run_adapter(out, line)
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertIn("openai-run:", r.stderr)
                self.assertNotIn("Traceback", r.stderr)
                self.assertEqual(self.requests, [])
                self.assertFalse(out.exists())

    def test_output_path_with_spaces(self):
        out = self.base / "it's an out dir" / "find ings.md"

        r = self.run_adapter(f"{out}  ")

        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(out.is_file(), r.stdout)
        self.assertEqual(out.read_text(), "REVIEW OK\n")

    def test_defaults(self):
        # a file called `none` must never be read as the accepted findings
        write(self.repo, "none", "NONE_FILE_BODY\n")
        for n, lines in enumerate(((), ("ACCEPTED: none",))):
            with self.subTest(lines=lines):
                out = self.base / f"out-{n}.md"
                r = self.run_adapter(out, *lines)
                self.assertEqual(r.returncode, 0, r.stderr)
                text = self.requests[-1]["input"]
                self.assertIn("===== DIFF origin/main...HEAD =====", text)
                self.assertIn("first.txt", text)
                self.assertIn("second.txt", text)
                self.assertNotIn("ACCEPTED FINDINGS", text)
                self.assertNotIn("NONE_FILE_BODY", text)
                self.assertEqual(out.read_text(), "REVIEW OK\n")


if __name__ == "__main__":
    unittest.main()
