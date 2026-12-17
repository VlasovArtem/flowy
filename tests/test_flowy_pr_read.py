"""bin/flowy-pr-comments reads every page or says it did not; bin/flowy-pr-post answers only the items it was given."""
import importlib.util
import json
import re
import subprocess
import sys
import unittest
from importlib.machinery import SourceFileLoader

from tests.helpers import BIN, ROOT
from tests.test_flowy_pr_feedback import (DEV, GRAPHQL, REPLIES, REV, FeedbackBase, cnode, graphql, more, review,
                                          thread)

REASONS = {"request-failed", "graphql-errors", "bad-answer", "no-pull-request", "no-acting-account", "null-node",
           "no-page-info", "edit-history", "repeated-cursor", "page-limit", "not-finished"}
OLD_TEXT = ("please fix", "also this")


def fvals(call):
    """The values passed with -f (strings) of one recorded gh call."""
    a = call["args"]
    return [a[i + 1] for i in range(len(a) - 1) if a[i] == "-f"]


class ReadBase(FeedbackBase):
    def graphql_calls(self):
        return [c for c in self.calls() if c["args"][:1] == ["api"] and "graphql" in c["args"]]

    def assert_marker(self, r, reason=None, code=3):
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, code, out)
        self.assertNotIn("Traceback", out)
        data = self.collected()
        self.assertIs(data["complete"], False)
        self.assertIn(data["reason"], REASONS)
        if reason:
            self.assertEqual(data["reason"], reason)
        self.assertEqual(data["items"], [])
        md = (self.pr / "comments.md").read_text()
        self.assertIn("incomplete", md)
        for text in OLD_TEXT:
            self.assertNotIn(text, md)
            self.assertNotIn(text, json.dumps(data))
            self.assertNotIn(text, (self.pr / "comments.json").read_text())
        return data


class ReadTest(ReadBase):
    def test_reads_every_page(self):
        t1 = thread("T1", [cnode(10, "t1 first")], nxt="TH1")
        t2 = thread("T2", [cnode(13, "t2 only")])
        self.put(graphql(threads=[t1], reviews=[review(30, "r first")], comments=[cnode(20, "c first")],
                         nxt_threads="TC1", nxt_reviews="RC1", nxt_comments="CC1"))
        self.put(more(["reviewThreads"], [t2]), 2)
        self.put(more(["node"], [cnode(11, "t1 second")]), 3)
        self.put(more(["reviews"], [review(31, "r second")]), 4)
        self.put(more(["comments"], [cnode(21, "c second")]), 5)
        r = self.collect()
        self.assertEqual(r.returncode, 0, r.stderr)
        data = self.collected()
        self.assertIs(data["complete"], True)
        got = {c["id"] for i in data["items"] for c in i["comments"]}
        self.assertEqual(got, {"10", "11", "13", "20", "21", "30", "31"})
        self.assertEqual([c["id"] for c in self.item_of("10")["comments"]], ["10", "11"])
        calls = self.graphql_calls()
        self.assertEqual(len(calls), 5)
        self.assertFalse([v for v in fvals(calls[0]) if v.startswith("after=")], "page 1 has no cursor")
        self.assertIn("after=TC1", fvals(calls[1]))
        self.assertIn("after=TH1", fvals(calls[2]))
        self.assertIn("t=T1", fvals(calls[2]))
        self.assertIn("after=RC1", fvals(calls[3]))
        self.assertIn("after=CC1", fvals(calls[4]))
        self.assertTrue(any("p=5" in c["fields"] for c in calls[:1]))
        # `viewer` is a User, not an Actor: GitHub rejects inline fragments on Bot, Organization, Mannequin in it
        q = next(v for v in fvals(calls[0]) if v.startswith("query="))
        sel = re.search(r"viewer\{([^{}]*)\}", q).group(1)
        self.assertNotIn("...", sel)
        self.assertEqual(sel.split(), ["__typename", "login", "databaseId"])

    def test_page_limit_and_repeated_cursor(self):
        # the same cursor again is a loop
        self.put(graphql(threads=[thread("T1", [cnode(10)])], nxt_threads="X"))
        r = self.collect()
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(self.collected()["reason"], "repeated-cursor")
        self.assertIn("incomplete read: repeated-cursor", r.stdout + r.stderr)

        # more pages than the limit
        self.reset_fake()
        for k in range(1, 5):
            if k == 1:
                self.put(graphql(threads=[thread("T1", [cnode(10)])], nxt_threads="c1"), 1)
            else:
                self.put(more(["reviewThreads"], [thread(f"T{k}", [cnode(10 + k)])], f"c{k}"), k)
        r = self.collect(FLOWY_TEST_PAGE_LIMIT="3")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(self.collected()["reason"], "page-limit")
        self.assertIn("incomplete read: page-limit", r.stdout + r.stderr)
        self.assertIn(len(self.graphql_calls()), (3, 4))

        # the test variable can only lower the limit; checked on the parsed value
        loader = SourceFileLoader("flowy_pr_comments", str(BIN / "flowy-pr-comments"))
        spec = importlib.util.spec_from_loader("flowy_pr_comments", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.assertEqual(mod.page_limit("3"), 3)
        self.assertEqual(mod.page_limit(None), 100)
        self.assertEqual(mod.page_limit("500"), 100)
        self.assertEqual(mod.page_limit("abc"), 100)

    def test_pr_argument_must_be_digits(self):
        r = self.script("flowy-pr-comments", "5; rm -rf", str(self.task))
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(self.calls(), [])
        r = self.script("flowy-pr-comments", "", str(self.task))
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(self.calls(), [])

    def test_incomplete_read_clears_feedback(self):
        def mutate(f):
            def prep(self):
                d = json.loads(json.dumps(GRAPHQL))
                f(d)
                self.put(d)
            return prep

        def pr_of(d):
            return d["data"]["repository"]["pullRequest"]

        def comment20(d):
            return pr_of(d)["comments"]["nodes"][0]

        def rate_limit(self):
            self.put(graphql(comments=[cnode(20, "also this")], nxt_comments="C1"))
            self.put_exit(2, 1, "gh: API rate limit exceeded (HTTP 403)")

        def page2_fails(self):
            self.put(graphql(comments=[cnode(20, "also this")], nxt_comments="C1"))
            self.put_exit(2, 1, "boom")

        def repo_fails(self):
            (self.fake / "repo.exit").write_text("1")

        def not_json(self):
            self.put("this is not json")

        def edit_history(d):
            c = comment20(d)
            c["lastEditedAt"] = "2026-01-05T00:00:00Z"
            c["userContentEdits"] = None

        cases = [
            ("repo view fails", "request-failed", repo_fails),
            ("page 2 fails", "request-failed", page2_fails),
            ("page 2 rate limited", "request-failed", rate_limit),
            ("errors with exit 0", "graphql-errors", mutate(lambda d: d.update(errors=[{"message": "nope"}]))),
            ("pull request null", "no-pull-request", mutate(lambda d: d["data"]["repository"].update(pullRequest=None))),
            ("viewer null", "no-acting-account", mutate(lambda d: d["data"].update(viewer=None))),
            ("viewer without id", "no-acting-account",
             mutate(lambda d: d["data"].update(viewer={"__typename": "User", "login": "dev"}))),
            ("null node", "null-node", mutate(lambda d: pr_of(d)["reviewThreads"]["nodes"].append(None))),
            ("missing pageInfo", "no-page-info", mutate(lambda d: pr_of(d)["comments"].pop("pageInfo"))),
            ("not json", "bad-answer", not_json),
            ("edit history null", "edit-history", mutate(edit_history)),
        ]
        for name, reason, prep in cases:
            with self.subTest(name):
                self.reset_fake()
                r = self.collect()
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("please fix", (self.pr / "comments.md").read_text())
                self.reset_fake()
                prep(self)
                r = self.collect()
                self.assert_marker(r, reason)
                self.assertIn(f"incomplete read: {reason}", r.stdout + r.stderr)

        # not an error: no edit history and nothing edited
        def no_edits(d):
            comment20(d)["userContentEdits"] = None

        def empty_edits(d):
            comment20(d)["userContentEdits"] = {"pageInfo": {"hasNextPage": False}, "nodes": []}

        for name, f in (("edits null, never edited", no_edits), ("edits empty, never edited", empty_edits)):
            with self.subTest(name):
                self.reset_fake()
                d = json.loads(json.dumps(GRAPHQL))
                f(d)
                self.put(d)
                r = self.collect()
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIs(self.collected()["complete"], True)

    def test_skip_rules(self):
        owner_note = cnode(41, "note", DEV)
        cases = [
            ("resolved thread", dict(threads=[thread("T1", [cnode(10, "x")], resolved=True)]), set()),
            ("approved review", dict(reviews=[review(30, "lgtm", state="APPROVED")]), set()),
            ("empty review", dict(reviews=[review(31, "  ")]), set()),
            ("owner note", dict(comments=[owner_note]), set()),
            ("owner /fix", dict(comments=[cnode(42, "/fix x", DEV)]), {"42"}),
            ("owner /fixture", dict(comments=[cnode(43, "/fixture x", DEV)]), set()),
            ("all together", dict(threads=[thread("T1", [cnode(10, "x")], resolved=True)],
                                  reviews=[review(30, "lgtm", state="APPROVED"), review(31, "  ")],
                                  comments=[owner_note, cnode(42, "/fix x", DEV), cnode(43, "/fixture x", DEV)]),
             {"42"}),
        ]
        for name, kw, want in cases:
            with self.subTest(name):
                self.reset_fake()
                self.put(graphql(**kw))
                r = self.collect()
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.open_ids(), want)

    def test_timeout_is_an_incomplete_read(self):
        loader = SourceFileLoader("flowy_pr_comments_t", str(BIN / "flowy-pr-comments"))
        spec = importlib.util.spec_from_loader("flowy_pr_comments_t", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)

        def boom(*a, **k):
            raise mod.GitHubTimeout(1)
        old = mod.run_gh
        mod.run_gh = boom
        try:
            with self.assertRaises(mod.Incomplete) as cm:
                mod.gh(self.task, ["api", "graphql"])
        finally:
            mod.run_gh = old
        self.assertEqual(cm.exception.reason, "request-failed")

    def test_failed_credential_leaves_marker(self):
        r = self.collect()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("please fix", (self.pr / "comments.md").read_text())
        (self.fake / "gh.log").unlink()
        (self.fake / "count").unlink()
        (self.fake / "fail-at").write_text("1")
        r = self.collect()
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.calls(), [])
        data = self.assert_marker(r, "not-finished", code=r.returncode)
        self.assertEqual(data["pr"], "5")
        self.assertNotIn("SENSITIVE", r.stdout + r.stderr)


class SkillTest(unittest.TestCase):
    def test_skill_stops_on_incomplete_read(self):
        text = (ROOT / "skills" / "flowy-pr-fixer" / "SKILL.md").read_text()
        section = re.search(r"^## 1\. Locate\n(.*?)^## 2\.", text, re.S | re.M).group(1)
        step = re.search(r"^4\. (.*?)(?=^5\. )", section, re.S | re.M).group(1)
        self.assertIn("Exit 3", step)
        self.assertIn("stop the round", step)
        fixer = (ROOT / "skills" / "flowy-pr-fixer" / "fixer.md").read_text()
        self.assertIn("(already answered)", fixer)


class PostTest(ReadBase):
    def one_thread(self, *comments, tid="T1"):
        self.put(graphql(threads=[thread(tid, list(comments))]))

    def test_post_only_items_of_a_complete_read(self):
        r = self.collect()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.write_replies([REPLIES[0]])
        original = (self.pr / "comments.json").read_text()

        def without_complete(d):
            d.pop("complete")

        def not_complete(d):
            d["complete"] = False

        def other_pr(d):
            d["pr"] = "6"

        for name, f in (("missing file", None), ("no complete", without_complete), ("complete false", not_complete),
                        ("other pr", other_pr)):
            with self.subTest(name):
                if f is None:
                    (self.pr / "comments.json").unlink()
                else:
                    d = json.loads(original)
                    f(d)
                    (self.pr / "comments.json").write_text(json.dumps(d))
                r = self.post()
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertEqual(self.posts(), [])
                self.assertIn("run flowy-pr-comments again", r.stderr)
                self.assertNotIn("Traceback", r.stderr)

        # a reply names the item; the thread to answer comes from the item, not from the reply
        (self.pr / "comments.json").write_text(original)
        item = self.item_of("10")
        bad = dict(self.reply(item, "answer"), reply_to=999)
        (self.pr / "replies.json").write_text(json.dumps([bad]))
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([[a for a in c["args"] if a.startswith("repos/")] for c in self.posts()],
                         [["repos/o/other/pulls/5/comments/10/replies"]])

    def test_whitespace_reply_is_no_reply(self):
        self.one_thread(cnode(10, "one"))
        self.assertEqual(self.collect().returncode, 0)
        item = self.item_of("10")
        (self.pr / "replies.json").write_text(json.dumps([self.reply(item, " \n ")]))
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.handled(), {item["id"], "10"})

    def test_comments_of_another_repo_are_refused(self):
        self.assertEqual(self.collect().returncode, 0)
        self.write_replies([REPLIES[0]])
        d = self.collected()
        d["repo"] = "o/elsewhere"
        (self.pr / "comments.json").write_text(json.dumps(d))
        r = self.post()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.posts(), [])
        self.assertIn("run flowy-pr-comments again", r.stderr)
        self.assertFalse((self.pr / "handled.json").exists())

    def test_unconfirmed_post_needs_a_new_read(self):
        self.one_thread(cnode(10, "please"))
        self.assertEqual(self.collect().returncode, 0)
        item = self.item_of("10")
        (self.pr / "replies.json").write_text(json.dumps([self.reply(item, "ok")]))
        r = self.post(FAKE_GH_POST="noid")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("the reply may have been posted; run flowy-pr-comments again before posting", r.stderr)
        self.assertIs(self.collected()["complete"], False)
        self.assertFalse([p for p in self.pr.iterdir() if p.name.endswith(".tmp")])
        # a plain re-run is refused and posts nothing
        r = self.post()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(len(self.posts()), 1)
        self.assertIn("run flowy-pr-comments again", r.stderr)

    def test_post_timeout_needs_a_new_read(self):
        self.one_thread(cnode(10, "please"))
        self.assertEqual(self.collect().returncode, 0)
        item = self.item_of("10")
        (self.pr / "replies.json").write_text(json.dumps([self.reply(item, "ok")]))
        code = ("import sys, runpy; sys.path.insert(0, %r); import flowy_github as g\n"
                "orig = g.run_gh\n"
                "def run(args, **k):\n"
                "    if args[:1] == ['api']:\n"
                "        raise g.GitHubTimeout(1)\n"
                "    return orig(args, **k)\n"
                "g.run_gh = run\n"
                "sys.argv = ['flowy-pr-post', '5', %r]\n"
                "runpy.run_path(%r, run_name='__main__')\n") % (
                    str(self.home / "bin"), str(self.task), str(self.home / "bin" / "flowy-pr-post"))
        r = subprocess.run([sys.executable, "-I", "-c", code], cwd=self.repo_b, env=self.env(),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("the reply may have been posted; run flowy-pr-comments again before posting", r.stderr)
        self.assertIs(self.collected()["complete"], False)
        self.assertNotIn("Traceback", r.stderr)

    def test_second_round_reply_is_posted(self):
        self.one_thread(cnode(10, "first"))
        self.assertEqual(self.collect().returncode, 0)
        first = self.item_of("10")
        (self.pr / "replies.json").write_text(json.dumps([self.reply(first, "done")]))
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.handled(), {first["id"], "10", "9001"})

        # the reply shows up in the thread together with a new comment
        self.one_thread(cnode(10, "first"), cnode(9001, "done\n\n<!-- flowy-reply 10 -->", DEV),
                        cnode(12, "and another thing"))
        r = self.collect()
        self.assertEqual(r.returncode, 0, r.stderr)
        items = self.collected()["items"]
        self.assertEqual([i["comment_ids"] for i in items], [["12"]])
        self.assertEqual(items[0]["reply_to"], 10)
        md = (self.pr / "comments.md").read_text().splitlines()
        self.assertIn("(already answered)", next(l for l in md if "first" in l and l.startswith("**")))
        self.assertNotIn("(already answered)", next(l for l in md if "and another thing" in l))
        (self.pr / "replies.json").write_text(json.dumps([self.reply(items[0], "second answer")]))
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([[a for a in c["args"] if a.startswith("repos/")] for c in self.posts()],
                         [["repos/o/other/pulls/5/comments/10/replies"]] * 2)
        self.assertEqual(self.handled(), {first["id"], items[0]["id"], "10", "9001", "12", "9002"})

    def test_reply_marker(self):
        self.one_thread(cnode(10, "one"), cnode(12, "two"))
        self.assertEqual(self.collect().returncode, 0)
        item = self.item_of("10")
        self.assertEqual(item["comment_ids"], ["10", "12"])
        self.assertRegex(item["id"], r"^12-[0-9a-f]{6}$")
        (self.pr / "replies.json").write_text(json.dumps([self.reply(item, "the approved text")]))
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([c["fields"] for c in self.posts()],
                         [["body=the approved text\n\n<!-- flowy-reply 10,12 -->"]])

    def test_lost_confirmation_is_not_answered_twice(self):
        self.one_thread(cnode(10, "please"))
        self.assertEqual(self.collect().returncode, 0)
        item = self.item_of("10")
        (self.pr / "replies.json").write_text(json.dumps([self.reply(item, "ok")]))
        r = self.post(FAKE_GH_POST="noid")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(len(self.posts()), 1)
        self.assertFalse((self.pr / "handled.json").exists() and self.handled(), "nothing is recorded")

        cases = [
            ("by the acting account", cnode(9001, "ok\n\n<!-- flowy-reply 10 -->", DEV), set()),
            ("crlf and spaces around the line", cnode(9001, "ok\r\n\r\n  <!-- flowy-reply 10 -->  \r\n", DEV), set()),
            ("by another account", cnode(9001, "ok\n\n<!-- flowy-reply 10 -->", REV), {"10", "9001"}),
            ("in the middle of a text", cnode(9001, "see <!-- flowy-reply 10 --> here", DEV), {"10", "9001"}),
            ("marker line followed by more text",
             cnode(9001, "ok\n\n<!-- flowy-reply 10 -->\n\nbut please also do X", DEV), {"10", "9001"}),
        ]
        for name, reply, want in cases:
            with self.subTest(name):
                self.one_thread(cnode(10, "please"), reply)
                r = self.collect()
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.open_ids(), want)

    def test_stale_reply_is_named(self):
        self.put(graphql(threads=[thread("T1", [cnode(10, "a")]), thread("T2", [cnode(14, "b")]),
                                  thread("T3", [cnode(16, "c")])]))
        self.assertEqual(self.collect().returncode, 0)
        a, b, c = self.item_of("10"), self.item_of("14"), self.item_of("16")
        (self.pr / "replies.json").write_text(json.dumps([self.reply(a, "answer a")]))
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.posts()), 1)

        # a comment arrives in the thread of B: its item gets a new id
        self.put(graphql(threads=[thread("T1", [cnode(10, "a"), cnode(9001, "answer a\n\n<!-- flowy-reply 10 -->", DEV)]),
                                  thread("T2", [cnode(14, "b"), cnode(15, "b again")]),
                                  thread("T3", [cnode(16, "c")])]))
        self.assertEqual(self.collect().returncode, 0)
        self.assertNotIn(b["id"], self.item_ids())
        self.assertIn(c["id"], self.item_ids())
        (self.pr / "replies.json").write_text(json.dumps([
            self.reply(a, "answer a"), self.reply(b, "answer b"), self.reply(c, "answer c")]))
        r = self.post()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(len(self.posts()), 2)
        self.assertEqual(self.posts()[1]["fields"], ["body=answer c\n\n<!-- flowy-reply 16 -->"])
        self.assertIn(b["id"], r.stderr)
        self.assertIn("not posted", r.stderr)
        self.assertNotIn(a["id"], r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_empty_reply_closes_all_comments(self):
        self.one_thread(cnode(10, "one"), cnode(11, "two"))
        self.assertEqual(self.collect().returncode, 0)
        item = self.item_of("10")
        self.assertEqual(item["comment_ids"], ["10", "11"])
        (self.pr / "replies.json").write_text(json.dumps([self.reply(item, "")]))
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.handled(), {item["id"], "10", "11"})
        r = self.collect()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.collected()["items"], [])


if __name__ == "__main__":
    unittest.main()
