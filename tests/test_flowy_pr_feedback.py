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
    rx = os.path.join(d, "repo.exit")
    if os.path.exists(rx):
        print("boom repo view", file=sys.stderr)
        sys.exit(int(open(rx).read().split()[0]))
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
    kp = os.path.join(d, "gql-count")
    k = (int(open(kp).read()) if os.path.exists(kp) else 0) + 1
    open(kp, "w").write(str(k))
    xp = os.path.join(d, f"graphql.{k}.exit")
    if os.path.exists(xp):
        lines = open(xp).read().split("\\n")
        sys.stderr.write("\\n".join(lines[1:]) + "\\n")
        sys.exit(int(lines[0]))
    fp = os.path.join(d, f"graphql.{k}.json")
    if not os.path.exists(fp):
        fp = os.path.join(d, "graphql.json")
    sys.stdout.write(open(fp).read())
    sys.exit(0)
if args[:1] == ["api"]:
    if mode == "post":
        leak()
    if os.environ.get("FAKE_GH_POST") == "noid":
        print("{}")
        sys.exit(0)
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

def acct(login, db_id, typ="User"):
    return {"__typename": typ, "login": login, "databaseId": db_id}


DEV = acct("dev", 1)
REV = acct("rev", 2)
PR_URL = "https://github.com/o/other/pull/5"


def page(nodes, nxt=None):
    return {"pageInfo": {"hasNextPage": nxt is not None, "endCursor": nxt}, "nodes": list(nodes)}


def cnode(cid, body="body", author=REV, at="2026-01-01T00:00:00Z", assoc="NONE", hunk="@@ -1 +1 @@"):
    return {"databaseId": cid, "author": author, "authorAssociation": assoc, "body": body, "createdAt": at,
            "url": f"{PR_URL}#r{cid}", "diffHunk": hunk, "lastEditedAt": None,
            "userContentEdits": {"pageInfo": {"hasNextPage": False}, "nodes": []}}


def thread(tid, comments, nxt=None, resolved=False, outdated=False, path="a.py", line=3):
    return {"id": tid, "isResolved": resolved, "isOutdated": outdated, "path": path, "line": line,
            "originalLine": line, "comments": page(comments, nxt)}


def review(rid, body, state="COMMENTED", author=REV, at="2026-01-03T00:00:00Z"):
    n = cnode(rid, body, author, at)
    n.pop("diffHunk")
    n.pop("createdAt")
    n.update({"state": state, "submittedAt": at, "url": f"{PR_URL}#pullrequestreview-{rid}"})
    return n


def graphql(threads=(), reviews=(), comments=(), viewer=DEV, owner=DEV, nxt_threads=None, nxt_reviews=None,
            nxt_comments=None):
    return {"data": {"viewer": viewer, "repository": {"pullRequest": {
        "url": PR_URL, "headRefName": "feature/x", "author": owner,
        "reviewThreads": page(threads, nxt_threads), "reviews": page(reviews, nxt_reviews),
        "comments": page(comments, nxt_comments)}}}}


def more(path, nodes, nxt=None):
    """A further page: the same path as page 1 and only its own list."""
    if path[0] == "node":
        return {"data": {"node": {"comments": page(nodes, nxt)}}}
    return {"data": {"repository": {"pullRequest": {path[0]: page(nodes, nxt)}}}}


GRAPHQL = graphql(threads=[thread("T1", [cnode(10, "please fix")])], comments=[cnode(20, "also this", at="2026-01-02T00:00:00Z")])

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
        shutil.copytree(BIN, self.home / "bin", ignore=shutil.ignore_patterns("__pycache__"))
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
        (d / "flowy.yaml").write_text(f"repo: {repo}\ngithub:\n  token_cmd: {script}\n"
                                      "review:\n  trusted_authors: [{login: rev, id: 2}]\n")
        (d / "features").mkdir()
        return d

    def env(self, **extra):
        # a run inside an agent session, a shell and CI behave the same
        e = {k: v for k, v in os.environ.items()
             if not k.startswith(("GH_", "FLOWY_", "FAKE_", "CLAUDECODE", "CLAUDE_CODE_", "CODEX_SANDBOX", "AGTERM_"))}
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

    def put(self, data, k=None):
        """The answer of the k-th GraphQL call of a collect (the default answer when k is None)."""
        name = "graphql.json" if k is None else f"graphql.{k}.json"
        (self.fake / name).write_text(data if isinstance(data, str) else json.dumps(data))

    def put_exit(self, k, code, err=""):
        (self.fake / f"graphql.{k}.exit").write_text(f"{code}\n{err}")

    def reset_fake(self):
        for p in list(self.fake.glob("graphql.*")) + [self.fake / n for n in ("repo.exit", "gh.log", "gql-count")]:
            p.unlink(missing_ok=True)
        self.put(GRAPHQL)

    def collect(self, task=None, **extra):
        """flowy-pr-comments for PR 5; the k of the numbered GraphQL answers counts from 1 for each collect."""
        (self.fake / "gql-count").unlink(missing_ok=True)
        return self.script("flowy-pr-comments", "5", str(task or self.task), **extra)

    def post(self, task=None, **extra):
        return self.script("flowy-pr-post", "5", str(task or self.task), **extra)

    def collected(self, pr=None):
        return json.loads(((pr or self.pr) / "comments.json").read_text())

    def item_ids(self, pr=None):
        return {i["id"] for i in self.collected(pr)["items"]}

    def open_ids(self, pr=None):
        return {c for i in self.collected(pr)["items"] for c in i["comment_ids"]}

    def item_of(self, comment_id, pr=None):
        return next(i for i in self.collected(pr)["items"] if comment_id in i["comment_ids"])

    def reply(self, item, body, approved=True):
        r = {"id": item["id"], "kind": item["kind"], "body": body, "approved": approved}
        if item["kind"] == "thread":
            r["reply_to"] = item["reply_to"]
        return r

    def write_replies(self, replies=REPLIES, pr=None):
        """Replies written by the key of their item (its first comment id); the item ids come from comments.json."""
        pr = pr or self.pr
        pr.mkdir(parents=True, exist_ok=True)
        by_first = {i["comment_ids"][0]: i["id"] for i in self.collected(pr)["items"]}
        (pr / "replies.json").write_text(json.dumps([dict(r, id=by_first.get(r["id"], r["id"])) for r in replies]))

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
        self.assertEqual([i["comment_ids"] for i in data["items"]], [["10"], ["20"]])
        self.assertTrue(data["complete"])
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
        self.assertEqual([c["fields"] for c in self.posts()],
                         [["body=done one\n\n<!-- flowy-reply 10 -->"], ["body=done two\n\n<!-- flowy-reply 20 -->"]])
        self.assertNotIn("never post this", json.dumps(self.calls()))
        self.assertEqual(self.handled(), {"10", "9001", "20", "9002"} | self.item_ids())

    def test_reply_retry_skips_recorded_success(self):
        r = self.collect()  # tokens 1 and 2
        self.assertEqual(r.returncode, 0, r.stderr)
        self.write_replies([REPLIES[0], REPLIES[1]])
        # token 3: repo view, 4: first reply, 5: second reply
        (self.fake / "fail-at").write_text("5")
        r = self.script("flowy-pr-post", "5", str(self.task))
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("SENSITIVE", r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(len(self.posts()), 1)
        # the acknowledged first reply is durable, parseable, and left no temp file behind
        self.assertEqual(self.handled(), {"10", "9001", self.item_of("10")["id"]})
        self.assertEqual(sorted(p.name for p in self.pr.iterdir()),
                         ["comments.json", "comments.md", "handled.json", "replies.json"])

        (self.fake / "fail-at").unlink()
        r = self.script("flowy-pr-post", "5", str(self.task))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("posted 1 replies", r.stdout)
        self.assertEqual([c["fields"] for c in self.posts()],
                         [["body=done one\n\n<!-- flowy-reply 10 -->"], ["body=done two\n\n<!-- flowy-reply 20 -->"]])
        self.assertEqual(self.handled(), {"10", "9001", "20", "9002"} | self.item_ids())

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
        r = self.collect()
        self.assertEqual(r.returncode, 0, r.stderr)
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
        # the collector needs a registered workspace for its policy
        r = self.script("flowy-pr-comments", "5", str(task), cwd=free, FLOWY_WS=None)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse(pr.exists())

        pr.mkdir()
        (pr / "comments.json").write_text(json.dumps({
            "complete": True, "reason": None, "pr": "5", "repo": "o/free", "withheld": [], "items": [
                {"id": "10-aaaaaa", "kind": "thread", "reply_to": 10, "comment_ids": ["10"]},
                {"id": "20-bbbbbb", "kind": "comment", "comment_ids": ["20"]}]}))
        self.write_replies(pr=pr)
        r = self.script("flowy-pr-post", "5", str(task), cwd=free, FLOWY_WS=None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(set(json.loads((pr / "handled.json").read_text())),
                         {"10", "9001", "20", "9002"} | self.item_ids(pr))
        calls = self.calls()
        self.assertEqual(len(calls), 3)
        for c in calls:
            self.assertEqual((c["token"], c["cwd"]), ("", str(free)))
        self.assertFalse(list(self.fake.glob("token-cwd-*.log")))


if __name__ == "__main__":
    unittest.main()
