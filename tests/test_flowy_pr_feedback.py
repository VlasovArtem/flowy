"""bin/flowy-pr-comments and bin/flowy-pr-post under the workspace GitHub credential
(copied engine, registered workspaces, fake gh and token commands)."""
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

from tests.helpers import BIN

HAS_YQ = shutil.which("yq") is not None

FAKE_GH = """#!/usr/bin/env python3
import json, os, subprocess, sys
d = os.environ["FAKE_DIR"]
args = sys.argv[1:]
tok = os.environ.get("GH_TOKEN", "")
mode = os.environ.get("FAKE_GH_LEAK", "")
VALUE = {"--hostname", "-f", "-F", "-q", "--jq", "-X", "--method", "--json", "-R", "--repo", "--raw-field", "--field"}


def operands(a):
    out, i = [], 1
    while i < len(a):
        if a[i] in VALUE:
            i += 2
        elif a[i].startswith("-"):
            i += 1
        else:
            out.append(a[i])
            i += 1
    return out


def fields(a):
    return [a[i + 1] for i in range(len(a) - 1) if a[i] in ("-f", "-F", "--raw-field", "--field")]


entry = {"args": args, "token": tok, "cwd": os.path.realpath(os.getcwd()), "fields": fields(args)}
with open(os.path.join(d, "gh.log"), "a") as f:
    f.write(json.dumps(entry) + "\\n")


def leak():
    print("out " + tok + " tail")
    print("boom " + tok + " tail", file=sys.stderr)
    sys.exit(1)


if args[:2] == ["repo", "view"]:
    given = [args[i + 1] for i in range(len(args) - 1) if args[i] in ("-R", "--repo")]
    if given:
        print(given[0].split("github.com/")[-1])
    else:
        url = subprocess.run(["git", "config", "remote.origin.url"], capture_output=True, text=True).stdout.strip()
        print(url.split("github.com/")[-1].removesuffix(".git"))
    sys.exit(0)
if args[:1] == ["api"] and "graphql" in args:
    if mode == "graphql":
        leak()
    sys.stdout.write(open(os.path.join(d, "graphql.json")).read())
    sys.exit(0)
if args[:1] == ["api"]:
    if mode == "post":
        leak()
    cp = os.path.join(d, "post-count")
    n = int(open(cp).read()) if os.path.exists(cp) else 0
    n += 1
    open(cp, "w").write(str(n))
    print(json.dumps({"id": 9000 + n}))
    sys.exit(0)
sys.exit(0)
"""

TOKEN_SH = """#!/bin/sh
pwd -P >> "$FAKE_DIR/token-cwd-{name}.log"
f="$FAKE_DIR/count"
n=$(cat "$f" 2>/dev/null || echo 0)
n=$((n+1))
echo "$n" > "$f"
if [ "$(cat "$FAKE_DIR/fail-at" 2>/dev/null)" = "$n" ]; then
  echo SENSITIVE-OUT
  echo SENSITIVE-ERR >&2
  exit 1
fi
echo "tok-{name}-$n"
"""

GRAPHQL = {"data": {"repository": {"pullRequest": {
    "url": "https://github.com/o/other/pull/5", "headRefName": "feature/x", "author": {"login": "dev"},
    "reviewThreads": {"nodes": [{
        "id": "T1", "isResolved": False, "isOutdated": False, "path": "a.py", "line": 3, "originalLine": 3,
        "comments": {"nodes": [{"databaseId": 10, "author": {"login": "rev"}, "body": "please fix",
                                "createdAt": "2026-01-01T00:00:00Z", "url": "https://github.com/o/other/pull/5#r10",
                                "diffHunk": "@@ -1 +1 @@"}]}}]},
    "reviews": {"nodes": []},
    "comments": {"nodes": [{"databaseId": 20, "author": {"login": "rev"}, "body": "also this",
                            "createdAt": "2026-01-02T00:00:00Z", "url": "https://github.com/o/other/pull/5#c20"}]},
}}}}

REPLIES = [
    {"id": "10", "kind": "thread", "reply_to": 10, "body": "done one", "approved": True},
    {"id": "20", "kind": "comment", "body": "done two", "approved": True},
    {"id": "30", "kind": "comment", "body": "never post this", "approved": False},
]


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd, check=True,
                   capture_output=True)


def make_exec(path, body):
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return p


@unittest.skipUnless(HAS_YQ, "yq is required")
class FeedbackBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(tmp.name).resolve()
        self.fake = self.base / "fake"
        self.fake.mkdir()
        make_exec(self.base / "fakebin" / "gh", FAKE_GH)
        self.home = self.base / "flowyhome"
        shutil.copytree(BIN, self.home / "bin")
        (self.home / "workspaces").mkdir()
        (self.fake / "graphql.json").write_text(json.dumps(GRAPHQL))
        # wsA owns the task; wsB registers the checkout the feedback is read from, with a different credential
        self.repo_a = self.repo("ownerrepo")
        self.repo_b = self.repo("other")
        self.ws_a = self.workspace("wsA", self.repo_a)
        self.workspace("wsB", self.repo_b)
        self.task = self.ws_a / "features" / "feat" / "tasks" / "1"
        self.task.mkdir(parents=True)
        self.pr = self.task / "pr"

    def repo(self, name):
        r = self.base / "repos" / name
        r.mkdir(parents=True)
        git(r, "init", "-q", "-b", "main")
        git(r, "remote", "add", "origin", f"https://github.com/o/{name}.git")
        (r / "README").write_text("x\n")
        git(r, "add", "-A")
        git(r, "commit", "-q", "-m", "init")
        return r.resolve()

    def workspace(self, name, repo):
        script = make_exec(self.base / "tokens" / f"{name}.sh", TOKEN_SH.format(name=name))
        d = self.home / "workspaces" / name
        d.mkdir(parents=True)
        (d / "flowy.yaml").write_text(f"repo: {repo}\ngithub:\n  token_cmd: {script}\n")
        (d / "features").mkdir()
        return d

    def env(self, **extra):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "FLOWY_", "FAKE_"))}
        e.pop("GITHUB_TOKEN", None)
        e["PATH"] = f"{self.base / 'fakebin'}{os.pathsep}{e['PATH']}"
        e["HOME"] = str(self.base)
        e["FAKE_DIR"] = str(self.fake)
        e["FLOWY_WS"] = "wsB"  # stale ambient workspace
        e["GH_DEBUG"] = "api"
        e.update(extra)
        return {k: v for k, v in e.items() if v is not None}

    def script(self, name, *args, cwd=None, **extra):
        r = subprocess.run([str(self.home / "bin" / name), *args], cwd=cwd or self.repo_b, env=self.env(**extra),
                           capture_output=True, text=True, timeout=60)
        return r

    def calls(self):
        p = self.fake / "gh.log"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def posts(self):
        return [c for c in self.calls() if c["args"][:1] == ["api"] and "graphql" not in c["args"]]

    def write_replies(self, replies=REPLIES):
        self.pr.mkdir(parents=True, exist_ok=True)
        (self.pr / "replies.json").write_text(json.dumps(replies))

    def handled(self):
        return set(json.loads((self.pr / "handled.json").read_text()))

    def assert_workspace_token(self, calls):
        self.assertTrue(calls)
        for c in calls:
            self.assertRegex(c["token"], r"^tok-wsA-\d+$", c)
            self.assertNotIn(c["token"], " ".join(c["args"]))


class FeedbackTest(FeedbackBase):
    def test_feedback_uses_workspace_without_changing_repo(self):
        r = self.script("flowy-pr-comments", "5", str(self.task))
        self.assertEqual(r.returncode, 0, r.stderr)
        reads = self.calls()
        self.assertEqual(len(reads), 2)
        self.assertEqual(reads[0]["args"][:2], ["repo", "view"])
        self.assertIn("graphql", reads[1]["args"])
        self.assert_workspace_token(reads)
        self.assertEqual(len({c["token"] for c in reads}), 2, "one token evaluation per gh call")
        # the checkout selects the repo; the task selects the credential
        for c in reads:
            self.assertEqual(c["cwd"], str(self.repo_b))
        graphql = next(c for c in reads if "graphql" in c["args"])
        self.assertIn("n=other", graphql["fields"])
        self.assertIn("o=o", graphql["fields"])
        self.assertEqual((self.fake / "token-cwd-wsA.log").read_text().split(), [str(self.repo_a)] * 2)
        self.assertFalse((self.fake / "token-cwd-wsB.log").exists())
        data = json.loads((self.pr / "comments.json").read_text())
        self.assertEqual([i["id"] for i in data["items"]], ["10", "20"])
        self.assertEqual(data["owner"], "dev")

        # approved replies post with the workspace token to the checkout-selected repo; unapproved never does
        self.write_replies()
        before = len(self.calls())
        r = self.script("flowy-pr-post", "5", str(self.task))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("posted 2 replies", r.stdout)
        after = self.calls()[before:]
        self.assert_workspace_token(after)
        self.assertEqual(after[0]["args"][:2], ["repo", "view"])
        urls = [[a for a in c["args"][1:] if a.startswith("repos/")] for c in self.posts()]
        self.assertEqual(urls, [["repos/o/other/pulls/5/comments/10/replies"], ["repos/o/other/issues/5/comments"]])
        self.assertEqual([c["fields"] for c in self.posts()], [["body=done one"], ["body=done two"]])
        self.assertNotIn("never post this", json.dumps(self.calls()))
        self.assertEqual(self.handled(), {"10", "9001", "20", "9002"})

    def test_reply_retry_skips_recorded_success(self):
        self.write_replies([REPLIES[0], REPLIES[1]])
        # token 1: repo view, 2: first reply, 3: second reply
        (self.fake / "fail-at").write_text("3")
        r = self.script("flowy-pr-post", "5", str(self.task))
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("SENSITIVE", r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(len(self.posts()), 1)
        # the acknowledged first reply is durable, parseable, and left no temp file behind
        self.assertEqual(self.handled(), {"10", "9001"})
        self.assertEqual(sorted(p.name for p in self.pr.iterdir()), ["handled.json", "replies.json"])

        (self.fake / "fail-at").unlink()
        r = self.script("flowy-pr-post", "5", str(self.task))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("posted 1 replies", r.stdout)
        self.assertEqual([c["fields"] for c in self.posts()], [["body=done one"], ["body=done two"]])
        self.assertEqual(self.handled(), {"10", "9001", "20", "9002"})

    def test_token_stays_out_of_diagnostics_argv_and_artifacts(self):
        def assert_safe(r, where):
            text = r.stdout + r.stderr
            self.assertNotIn("SENSITIVE", text, where)
            self.assertNotRegex(text, r"tok-ws", where)
            self.assertNotIn("Traceback", text, where)
            self.assertTrue(r.stderr.strip(), where)

        # a failing token command: output is private, the diagnostic names the workspace and the setting
        (self.fake / "fail-at").write_text("1")
        r = self.script("flowy-pr-comments", "5", str(self.task))
        self.assertNotEqual(r.returncode, 0)
        assert_safe(r, "token command failure")
        self.assertRegex(r.stderr, r"wsA")
        self.assertRegex(r.stderr, r"token_cmd")
        self.assertEqual(self.calls(), [])
        (self.fake / "fail-at").unlink()

        # gh itself echoes the token on failure: nothing printed, saved or recorded in argv carries it
        r = self.script("flowy-pr-comments", "5", str(self.task), FAKE_GH_LEAK="graphql")
        self.assertNotEqual(r.returncode, 0)
        assert_safe(r, "graphql failure")
        self.write_replies([REPLIES[0]])
        r = self.script("flowy-pr-post", "5", str(self.task), FAKE_GH_LEAK="post")
        self.assertNotEqual(r.returncode, 0)
        assert_safe(r, "post failure")
        self.assertFalse((self.pr / "handled.json").exists() and self.handled(), "a failed post is not acknowledged")

        for c in self.calls():
            self.assertNotIn(c["token"], " ".join(c["args"]))
        for path in self.task.rglob("*"):
            if path.is_file():
                self.assertNotRegex(path.read_text(), r"tok-ws", path.name)

        # a successful run saves feedback files without the token
        r = self.script("flowy-pr-comments", "5", str(self.task))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotRegex(r.stdout + r.stderr, r"tok-ws")
        for name in ("comments.json", "comments.md"):
            self.assertNotRegex((self.pr / name).read_text(), r"tok-ws")

    def test_standalone_task_runs_gh_natively(self):
        free = self.repo("free")  # no workspace registers this checkout
        task = self.base / "standalone" / "tasks" / "1"
        task.mkdir(parents=True)
        pr = task / "pr"
        r = self.script("flowy-pr-comments", "5", str(task), cwd=free, FLOWY_WS=None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([i["id"] for i in json.loads((pr / "comments.json").read_text())["items"]], ["10", "20"])
        pr.mkdir(exist_ok=True)
        (pr / "replies.json").write_text(json.dumps(REPLIES))
        r = self.script("flowy-pr-post", "5", str(task), cwd=free, FLOWY_WS=None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(set(json.loads((pr / "handled.json").read_text())), {"10", "9001", "20", "9002"})
        calls = self.calls()
        self.assertEqual(len(calls), 5)
        for c in calls:
            self.assertEqual((c["token"], c["cwd"]), ("", str(free)))
        self.assertFalse(list(self.fake.glob("token-cwd-*.log")))


if __name__ == "__main__":
    unittest.main()
