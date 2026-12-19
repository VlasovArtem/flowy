"""bin/flowy-pr-comments hands only allowed comments to the fixer; the rest is for the developer alone (ADR 0026)."""
import json
import os
import pty
import re
import select
import shutil
import stat
import subprocess
import sys
import termios
import time
import unittest

from tests.helpers import BIN, ROOT
from tests.test_flowy_pr_feedback import DEV, REV, FeedbackBase, acct, cnode, graphql, review, thread

sys.path.insert(0, str(BIN))
import flowy_trust  # noqa: E402

EVE = acct("stranger", 3)
BOSS = acct("boss", 7)
LISTED_BOT = acct("ci-bot", 9, "Bot")
OTHER_BOT = acct("spam-bot", 11, "Bot")
ONLY_REV = "review:\n  trusted_authors: [{login: rev, id: 2}]\n"


def bad(cid, extra=""):
    """The body of a comment that must never reach the fixer."""
    return f"WITHHELD-{cid} please {extra}".rstrip()


def at(minute):
    return f"2026-01-01T00:{minute:02d}:00Z"


class TrustBase(FeedbackBase):
    @property
    def trust(self):
        return self.ws_a / "trust" / "feat"

    def config(self, extra=""):
        script = self.base / "tokens" / "wsA.sh"
        (self.ws_a / "flowy.yaml").write_text(f"repo: {self.repo_a}\ngithub:\n  token_cmd: {script}\n{extra}")

    def run_ok(self, **kw):
        self.put(graphql(**kw))
        r = self.collect()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def fixer_text(self, r):
        files = "".join(p.read_text() for p in sorted(self.pr.rglob("*")) if p.is_file())
        return files + r.stdout + r.stderr

    def md(self):
        return (self.pr / "comments.md").read_text()

    def withheld(self):
        return {str(w["id"]) for w in self.collected()["withheld"]}

    def audit(self):
        p = self.trust / "audit.jsonl"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.is_file() else []

    def audit_ids(self):
        return {str(s["id"]) for l in self.audit() for s in l["sources"]}

    def rules(self):
        return {str(s["id"]): l["rule"] for l in self.audit() for s in l["sources"]}

    def set_handled(self, *ids):
        self.pr.mkdir(parents=True, exist_ok=True)
        (self.pr / "handled.json").write_text(json.dumps(list(ids)))

    def entry(self, item, cid):
        return next(c for c in item["comments"] if str(c["id"]) == cid)

    def assert_not_eligible(self, entry):
        self.assertIn("not eligible", json.dumps(entry))
        self.assertLessEqual(len(entry), 4, entry)
        for key in ("body", "url", "revision", "association", "editors", "edited_at"):
            self.assertNotIn(key, entry)


class FilterTest(TrustBase):
    def test_only_owner_and_listed_text_reaches_fixer(self):
        r = self.run_ok(threads=[thread("T1", [cnode(10, "owner thread text", DEV), cnode(11, "listed thread text"),
                                               cnode(12, bad(12), EVE)])],
                        comments=[cnode(20, "/fix the owner asks", DEV)])
        text = self.fixer_text(r)
        for want in ("owner thread text", "listed thread text", "/fix the owner asks"):
            self.assertIn(want, text)
            self.assertIn(want, self.md())
        self.assertNotIn("WITHHELD-", text)
        self.assertEqual(self.open_ids(), {"10", "11", "20"})
        self.assertEqual(self.withheld(), {"12"})

    def test_default_list_is_empty(self):
        self.config()
        r = self.run_ok(threads=[thread("T1", [cnode(10, "owner only text", DEV)])],
                        comments=[cnode(20, bad(20), REV), cnode(21, bad(21), EVE)])
        items = self.collected()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["comment_ids"], ["10"])
        self.assertIn("owner only text", self.md())
        self.assertEqual(self.withheld(), {"20", "21"})
        self.assertNotIn("WITHHELD-", self.fixer_text(r))

    def test_owner_notes_and_approvals_are_not_feedback(self):
        r = self.run_ok(comments=[cnode(20, "just my note", DEV), cnode(21, "/fixture x", DEV), cnode(22, "real one")],
                        reviews=[review(30, bad(30), state="APPROVED", author=EVE), review(31, "  ", author=EVE)])
        self.assertEqual(self.open_ids(), {"22"})
        self.assertEqual(self.withheld(), set())
        self.assertEqual(self.audit_ids(), {"22"})
        self.assertIn("0 withheld", r.stdout)
        text = self.fixer_text(r)
        for absent in ("just my note", "/fixture x", "WITHHELD-"):
            self.assertNotIn(absent, text)

    def test_foreign_pr_owner_is_withheld(self):
        r = self.run_ok(owner=BOSS, threads=[thread("T1", [cnode(10, bad(10), BOSS)])],
                        comments=[cnode(20, bad(20), BOSS), cnode(21, "/fix " + bad(21), BOSS)])
        self.assertEqual(self.collected()["items"], [])
        self.assertEqual(self.withheld(), {"10", "20", "21"})
        self.assertEqual(set(self.rules().values()), {"unlisted-author"})
        self.assertNotIn("WITHHELD-", self.fixer_text(r))

    def test_withheld_text_only_under_trust(self):
        odd = "ev il`$(touch-x)"
        data = dict(threads=[thread("T1", [cnode(10, bad(10), EVE)])],
                    reviews=[review(30, bad(30), author=EVE)],
                    comments=[cnode(20, bad(20), acct(odd, 13))])
        r = self.run_ok(**data)
        withheld = self.collected()["withheld"]
        self.assertEqual({str(w["id"]) for w in withheld}, {"10", "20", "30"})
        for w in withheld:
            self.assertEqual(set(w), {"id", "kind", "author"})
        self.assertEqual({str(w["id"]): (w["kind"], w["author"]) for w in withheld},
                         {"10": ("thread", "stranger"), "30": ("review", "stranger"), "20": ("comment", "unknown")})
        self.assertIn("not eligible", self.md())
        text = self.fixer_text(r)
        self.assertNotIn("WITHHELD-", text)
        self.assertNotIn("touch-x", text)
        audit = (self.trust / "audit.jsonl").read_text()
        self.assertNotIn("touch-x", audit)
        self.assertIn("unknown", [s["author"] for l in self.audit() for s in l["sources"]])

        self.assertIn("3 withheld (3 new)", r.stdout)
        show = next(l for l in r.stdout.splitlines() if "--show" in l)
        self.assertIn("flowy-pr-comments", show)
        self.assertIn(str(self.task), show)

        saved = self.trust / "feedback" / "pr-5.json"
        self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)
        raw = json.loads(saved.read_text())
        self.assertEqual(set(raw), {"pr", "repo", "read_at", "comments"})
        self.assertEqual(raw["repo"], "o/other")
        by_id = {str(c["id"]): c for c in raw["comments"]}
        self.assertEqual(set(by_id), {"10", "20", "30"})
        for cid, c in by_id.items():
            self.assertEqual(c["body"], bad(cid))
            self.assertLessEqual({"kind", "id", "author", "association", "created_at", "edited_at", "editor",
                                  "revision", "form", "decision", "rule", "thread"}, set(c))
            self.assertEqual(c["form"], "verbatim")
            self.assertEqual(c["edited_at"], "unknown")
            self.assertRegex(c["revision"], r"^sha256:[0-9a-f]{64}$")
            self.assertEqual(c["decision"], "deny")
        self.assertEqual((by_id["10"]["author"]["id"], by_id["10"]["author"]["type"]), (3, "User"))

        r = self.run_ok(**data)
        self.assertIn("3 withheld (0 new)", r.stdout)

        before = saved.read_text()
        (self.fake / "repo.exit").write_text("1")
        r = self.collect()
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(saved.read_text(), before)

    def test_own_posts_are_not_eligible(self):
        reply = cnode(9001, "OWNREPLY-TEXT done\n\n<!-- flowy-reply 10 -->", DEV)
        data = dict(threads=[thread("T1", [cnode(10, "first ask"), reply, cnode(12, "second ask")])])
        for name, handled in (("post recorded", ("10", "9001")), ("post not recorded", ())):
            with self.subTest(name):
                shutil.rmtree(self.ws_a / "trust", ignore_errors=True)
                self.set_handled(*handled)
                r = self.run_ok(**data)
                self.assertEqual(self.open_ids(), {"12"})
                self.assertEqual(self.withheld(), set())
                self.assertIn("reply by flowy", self.md())
                self.assertNotIn("OWNREPLY-TEXT", self.fixer_text(r))
                self.assertEqual(self.audit_ids(), {"12"})

    def test_edited_deleted_and_bot_comments(self):
        self.config("review:\n  trusted_authors: [{login: rev, id: 2}, {login: ci-bot, id: 9}]\n")
        edited = cnode(10, bad(10), REV)
        edited["lastEditedAt"] = at(5)
        edited["userContentEdits"] = {"pageInfo": {"hasNextPage": False}, "nodes": [{"editor": EVE}]}
        r = self.run_ok(comments=[edited, cnode(11, bad(11), None), cnode(12, bad(12), OTHER_BOT),
                                  cnode(13, "bot finding text", LISTED_BOT)])
        self.assertEqual(self.open_ids(), {"13"})
        self.assertIn("bot finding text", self.md())
        self.assertEqual(self.withheld(), {"10", "11", "12"})
        self.assertEqual(self.rules(), {"10": "edited-by-other", "11": "unknown-author", "12": "unlisted-bot",
                                        "13": "trusted-author"})
        self.assertNotIn("WITHHELD-", self.fixer_text(r))

    def test_invalid_settings_stop_the_read(self):
        self.run_ok(comments=[cnode(20, "earlier feedback text")])
        self.config("review:\n  trusted_authors: [alice]\n")
        lines = len(self.audit())
        (self.fake / "gh.log").unlink()
        r = self.collect()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("review.trusted_authors", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(self.calls(), [])
        data = self.collected()
        self.assertEqual((data["complete"], data["reason"], data["items"]), (False, "invalid-settings", []))
        self.assertIn("invalid-settings", self.md())
        self.assertNotIn("earlier feedback text", self.fixer_text(r))
        self.assertEqual(len(self.audit()), lines)

    def test_mixed_thread(self):
        r = self.run_ok(threads=[thread("T1", [cnode(10, bad(10), EVE, hunk="@@ -2 +2 @@ HUNKTEXT"),
                                               cnode(11, "listed follow up")], path="src/x.py", line=7)])
        items = self.collected()["items"]
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["comment_ids"], ["11"])
        self.assertEqual(str(item["reply_to"]), "10")
        self.assertEqual((item["path"], item["line"]), ("src/x.py", 7))
        self.assertIn("HUNKTEXT", item["hunk"])
        self.assert_not_eligible(self.entry(item, "10"))
        self.assertTrue(item["url"].endswith("#r11"), item["url"])
        self.assertNotIn("#r10", self.fixer_text(r))
        self.assertTrue(any("not eligible" in l and "10" in l and "stranger" in l for l in self.md().splitlines()))
        self.assertIn("src/x.py:7", self.md())
        self.assertIn("HUNKTEXT", self.md())
        self.assertNotIn("WITHHELD-", self.fixer_text(r))

    def test_thread_with_only_withheld_open_comments(self):
        data = dict(threads=[thread("T1", [cnode(10, "listed earlier"), cnode(11, bad(11), EVE)])])
        self.set_handled("10")
        for new in ("(1 new)", "(0 new)"):
            with self.subTest(new):
                r = self.run_ok(**data)
                self.assertEqual(self.collected()["items"], [])
                self.assertEqual(self.withheld(), {"11"})
                self.assertIn(f"1 withheld {new}", r.stdout)
                self.assertNotIn("WITHHELD-", self.fixer_text(r))
        self.set_handled("10", "11")
        r = self.run_ok(**data)
        self.assertEqual(self.collected()["items"], [])
        self.assertEqual(self.withheld(), set())
        self.assertNotIn("stranger", self.md())
        self.assertNotIn("listed earlier", self.md())
        self.assertNotIn("WITHHELD-", self.fixer_text(r))

    def test_summary_names_the_newly_withheld_ids(self):
        older = cnode(20, bad(20), EVE)
        r = self.run_ok(comments=[older])
        self.assertIn("new withheld ids: 20", r.stdout.splitlines())
        data = dict(threads=[thread("T1", [cnode(10, bad(10), EVE)])], comments=[older])
        r = self.run_ok(**data)
        self.assertIn("new withheld ids: 10", r.stdout.splitlines())
        for w in self.collected()["withheld"]:
            self.assertEqual(set(w), {"id", "kind", "author"})
        r = self.run_ok(**data)
        self.assertNotIn("new withheld ids", r.stdout)

    def test_audit_line_per_judged_comment(self):
        data = dict(comments=[cnode(20, "allowed body text"), cnode(21, bad(21), EVE)])
        self.run_ok(**data)
        lines = self.audit()
        self.assertEqual(len(lines), 2)
        got = {str(l["sources"][0]["id"]): l for l in lines}
        for cid, decision, rule, author in (("20", "allow", "trusted-author", "rev"),
                                            ("21", "deny", "unlisted-author", "stranger")):
            line = got[cid]
            self.assertEqual(set(line), set(flowy_trust.FIELDS))
            self.assertRegex(line["time"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|\+00:00)$")
            want = {"feature": "feat", "task": "1", "session": "unknown", "role": "pr-fixer", "provider": "unknown",
                    "runtime": "harness", "action": "read", "target": "o/other#5", "decision": decision,
                    "rule": rule, "enforced_by": "flowy-pr-comments", "approval": None}
            self.assertEqual({k: line[k] for k in want}, want)
            self.assertEqual(len(line["sources"]), 1)
            src = line["sources"][0]
            self.assertEqual((src["kind"], src["author"]), ("comment", author))
            self.assertRegex(src["revision"], r"^sha256:[0-9a-f]{64}$")

        (self.fake / "gql-count").unlink()
        self.put_exit(1, 1, "boom")
        r = self.collect()
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(self.audit()), 3)
        last = self.audit()[-1]
        self.assertEqual((last["rule"], last["decision"], last["sources"], last["target"]),
                         ("incomplete-read", "deny", [], "o/other#5"))

        self.reset_fake()
        self.run_ok()
        self.assertEqual(len(self.audit()), 3)

        self.put(graphql(**data))
        r = self.collect(CLAUDE_CODE_SESSION_ID="s1")
        self.assertEqual(r.returncode, 0, r.stderr)
        last = self.audit()[-1]
        self.assertEqual((last["session"], last["provider"], last["runtime"]), ("s1", "claude", "harness"))

        raw = (self.trust / "audit.jsonl").read_text()
        for absent in ("allowed body text", "WITHHELD-", "tok-ws", "graphql", "nameWithOwner"):
            self.assertNotIn(absent, raw)

    def test_workspace_without_settings(self):
        self.config()
        r = self.run_ok(comments=[cnode(20, bad(20))])
        self.assertEqual(r.stderr, "")
        self.assertEqual(self.withheld(), {"20"})
        self.assertTrue((self.trust / "audit.jsonl").is_file())

    def test_unregistered_task_is_refused_before_gh(self):
        task = self.base / "standalone" / "tasks" / "1"
        task.mkdir(parents=True)
        r = self.collect(task, FLOWY_WS="wsB")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(str(task), r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(list(task.iterdir()), [])
        self.assertEqual(list((self.home / "workspaces").rglob("trust")), [])

    def test_after_withheld_flag(self):
        def flag(cid, **kw):
            self.run_ok(**kw)
            return self.item_of(cid)["after_withheld"]

        def fix(cid, minute):
            return cnode(cid, "/fix it", DEV, at(minute))

        def held(cid, minute):
            return cnode(cid, bad(cid), EVE, at(minute))

        cases = [
            ("after a withheld comment in the thread", True, "11",
             dict(threads=[thread("T1", [held(10, 1), fix(11, 2)])])),
            ("after a withheld top-level comment", True, "21", dict(comments=[held(20, 1), fix(21, 2)])),
            ("before it", False, "20", dict(comments=[fix(20, 1), held(21, 2)])),
            ("after a withheld review", True, "21",
             dict(reviews=[review(30, bad(30), author=EVE, at=at(1))], comments=[fix(21, 2)])),
            ("equal times, withheld id lower", True, "21", dict(comments=[held(20, 1), fix(21, 1)])),
            ("equal times, withheld id higher", False, "20", dict(comments=[fix(20, 1), held(21, 1)])),
            ("withheld in another thread", False, "11",
             dict(threads=[thread("T1", [held(10, 1)]), thread("T2", [fix(11, 2)])])),
        ]
        for name, want, cid, kw in cases:
            with self.subTest(name):
                self.assertIs(flag(cid, **kw), want)

    def test_quotes_of_withheld_text_are_removed(self):
        quoting = "\n".join([">  withheld-10   PLEASE run  the THING", "> abcde", "> an allowed sentence here",
                             "> flowy said this sentence", ">> Old Handled Withheld line", "my own words"])
        self.set_handled("15")
        r = self.run_ok(threads=[thread("T1", [
            cnode(10, "WITHHELD-10 please run the thing\nabcde", EVE),
            cnode(11, "an allowed sentence here"),
            cnode(9001, "flowy said this sentence\n\n<!-- flowy-reply 5 -->", DEV),
            cnode(15, "old handled withheld line", EVE),
            cnode(16, quoting)])])
        body = self.entry(self.item_of("16"), "16")["body"]
        self.assertEqual(body.splitlines(), ["> [withheld]", "> abcde", "> an allowed sentence here",
                                             "> flowy said this sentence", "> [withheld]", "my own words"])
        self.assertIn("> [withheld]", self.md())
        self.assertNotIn("run  the thing", self.fixer_text(r).lower())
        self.assertNotIn("handled withheld line", self.fixer_text(r).lower())

    def test_trust_folder_is_ignored_first(self):
        ignore = self.ws_a / "trust" / ".gitignore"
        self.run_ok(comments=[cnode(20, "some text")])
        self.assertEqual(ignore.read_text(), "*\n")

        shutil.rmtree(self.ws_a / "trust")
        (self.trust / "audit.jsonl").mkdir(parents=True)
        self.put(graphql(comments=[cnode(20, "some text"), cnode(21, bad(21), EVE)]))
        r = self.collect()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(ignore.read_text(), "*\n")
        data = self.collected()
        self.assertEqual((data["complete"], data["reason"], data["items"]), (False, "records-failed", []))
        self.assertNotIn("some text", self.fixer_text(r))

        # the failed run kept no ids, so the comment is still new after the repair
        (self.trust / "audit.jsonl").rmdir()
        r = self.run_ok(comments=[cnode(20, "some text"), cnode(21, bad(21), EVE)])
        self.assertIn("1 withheld (1 new)", r.stdout)
        (self.trust / "audit.jsonl").unlink()
        (self.trust / "audit.jsonl").mkdir()

        # an incomplete read whose audit line cannot be written says so and stays an incomplete read
        (self.fake / "repo.exit").write_text("1")
        r = self.collect()
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("audit", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_one_marker_rule(self):
        self.run_ok(comments=[cnode(20, "please"), cnode(22, "also")])
        items = self.collected()["items"]
        (self.pr / "replies.json").write_text(json.dumps([self.reply(i, "done") for i in items]))
        r = self.post()
        self.assertEqual(r.returncode, 0, r.stderr)
        bodies = [c["fields"][0].removeprefix("body=") for c in self.posts()]
        self.assertEqual([flowy_trust.answered_ids(b) for b in bodies], [[20], [22]])
        for name, sep in (("LF", "\n"), ("CRLF", "\r\n")):
            with self.subTest(name):
                body = bodies[0].replace("\n", sep)
                self.assertEqual(flowy_trust.answered_ids(body), [20])
                comment = {"author": {"login": "dev", "id": 1, "type": "User"}, "body": body, "editors": [],
                           "editors_complete": True}
                self.assertEqual(flowy_trust.judge(comment, 1, 1, []), ("deny", "own-post"))
                (self.pr / "handled.json").unlink(missing_ok=True)
                self.run_ok(comments=[cnode(20, "please"), cnode(9001, body, DEV)])
                self.assertEqual(self.open_ids(), set())
        for script in ("flowy-pr-comments", "flowy-pr-post"):
            source = (BIN / script).read_text()
            self.assertIn("flowy_trust", source, script)
            self.assertNotRegex(source, r"re\.\w+\(.*flowy-reply", script)
            self.assertNotIn('"<!-- flowy-reply', source, script)


class ShowTest(TrustBase):
    def on_pty(self, *args, **extra):
        """(exit code, output) of the collector with its stdout on a terminal and no stdin."""
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        attrs = termios.tcgetattr(slave)
        attrs[1] &= ~termios.OPOST  # the output as written: no added CR, no expanded tab
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        try:
            p = subprocess.Popen([str(self.home / "bin" / "flowy-pr-comments"), *args], cwd=self.repo_b,
                                 env=self.env(**extra), stdin=subprocess.DEVNULL, stdout=slave,
                                 stderr=subprocess.PIPE)
        finally:
            os.close(slave)
        out, deadline = b"", time.monotonic() + 20
        try:
            while True:
                left = deadline - time.monotonic()
                self.assertGreater(left, 0, "no end of output")
                if not select.select([master], [], [], left)[0]:
                    continue
                try:
                    chunk = os.read(master, 4096)
                except OSError:  # Linux: EIO at the end
                    break
                if not chunk:
                    break
                out += chunk
            err = p.communicate(timeout=20)[1]
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
        return p.returncode, (out + err).decode()

    def test_show_needs_a_terminal(self):
        self.run_ok(comments=[cnode(20, bad(20), EVE)])
        r = self.script("flowy-pr-comments", "--show", "5", str(self.task))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("WITHHELD-", r.stdout + r.stderr)
        for name, value in (("CLAUDECODE", "1"), ("CLAUDE_CODE_SESSION_ID", "s1"), ("CODEX_SANDBOX", "1")):
            with self.subTest(name):
                code, out = self.on_pty("--show", "5", str(self.task), **{name: value})
                self.assertEqual(code, 1, out)
                self.assertNotIn("WITHHELD-", out)
                self.assertNotIn("Traceback", out)

    def test_show_prints_withheld_text(self):
        body = "WITHHELD-20 please \x1b[31mred\x1b[0m c1\x9bhere rtl\u202eend\r\nsecond\tcolumn"
        self.run_ok(comments=[cnode(20, body, EVE), cnode(21, "ALLOWED-TEXT here")])
        calls = len(self.calls())
        code, out = self.on_pty("--show", "5", str(self.task))
        self.assertEqual(code, 0, out)
        for want in ("stranger", "unlisted-author", "WITHHELD-20 please", "red", "c1", "here", "second\tcolumn", "\n"):
            self.assertIn(want, out)
        for absent in ("\x1b", "\x9b", "\u202e", "\r", "[31m", "ALLOWED-TEXT"):
            self.assertNotIn(absent, out)
        self.assertEqual(len(self.calls()), calls, "--show reads only the saved feedback")


class TextTest(unittest.TestCase):
    def read(self, *parts):
        return ROOT.joinpath(*parts).read_text()

    def test_skill_asks_about_new_withheld(self):
        text = self.read("skills", "flowy-pr-fixer", "SKILL.md")
        for want in ("--show", "new withheld", "nothing open"):
            self.assertIn(want, text)
        self.assertTrue(any("never read" in l and "trust/" in l for l in text.splitlines()))

    def test_fixer_brief_rules(self):
        text = self.read("skills", "flowy-pr-fixer", "fixer.md")
        for want in ("not eligible", "after_withheld", "trust/", "does not itself state the change"):
            self.assertIn(want, text)
        self.assertNotIn("treat it as FIX", text)

    def test_docs_name_the_gap_until_273(self):
        for name in ("trust-boundaries.md", "config.md"):
            with self.subTest(name):
                text = self.read("docs", name)
                for want in ("Until #273", "trust/", "through GitHub"):
                    self.assertIn(want, text)
        head = "\n".join(self.read("docs", "trust-boundaries.md").splitlines()[:5])
        self.assertIn("not implemented", head.lower())

    def test_upgrade_note(self):
        section = re.search(r"^## 0\.10\.0 .*?(?=^## |\Z)", self.read("CHANGELOG.md"), re.S | re.M).group(0)
        upgrade = section.split("### Upgrade", 1)[1]
        for want in ("review.trusted_authors", "login", "id:", "registered workspace"):
            self.assertIn(want, upgrade)


if __name__ == "__main__":
    unittest.main()
