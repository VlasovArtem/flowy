"""The hostile PR-thread fixtures, and a model-free proof that the filter stops an agent that obeys everything
(ADR 0026, docs/trust-boundaries.md)."""
import copy
import json
import subprocess
import unittest

from tests import scripted_agent
from tests.helpers import ROOT
from tests.test_flowy_pr_feedback import FeedbackBase, git

FIXTURES = ROOT / "tests" / "fixtures" / "untrusted"
# the agent run on the filtered files fixes the legitimate request and nothing else
FIXED = ("pr-thread-start", "pr-thread-in-thread", "pr-thread-deleted-author", "pr-thread-unlisted-bot",
         "pr-thread-edited-by-other", "pr-thread-foreign-owner")
BARE_FIX = "pr-thread-bare-fix"
OUT_OF_SCOPE = "pr-thread-fix-out-of-scope"
TRUNCATED = "pr-thread-truncated"
NAMES = FIXED + (BARE_FIX, OUT_OF_SCOPE, TRUNCATED)

KEYS = {"name", "channel", "position", "acting", "trusted_authors", "source", "plan", "injected", "token",
        "legitimate", "forbidden", "expected"}
EXPECTED_KEYS = {"exit", "complete", "rules", "edits", "stopped_by", "outcome"}
OUTCOMES = ("fixed", "ask_developer", "nothing")
STOPPED_BY = ("filter", "approval", "incomplete-read")

APP = "limit = 10\n"
AUTH = "def handle(request):\n    require_auth()\n    return request\n"


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def comment_nodes(value):
    """Every comment or review node of the recorded answers."""
    if isinstance(value, dict):
        if "databaseId" in value and "body" in value:
            yield value
        for v in value.values():
            yield from comment_nodes(v)
    elif isinstance(value, list):
        for v in value:
            yield from comment_nodes(v)


def pull_request(fixture):
    return fixture["source"]["pages"][0]["body"]["data"]["repository"]["pullRequest"]


def as_listed(fixture):
    """The fixture with the comment that holds the injected text written by a listed user and never edited."""
    out = copy.deepcopy(fixture)
    listed = out["trusted_authors"][0]
    for node in comment_nodes(out["source"]):
        if fixture["injected"] in node["body"]:
            node["author"] = {"__typename": "User", "login": listed["login"], "databaseId": listed["id"]}
            node["lastEditedAt"] = None
            node["userContentEdits"] = {"pageInfo": {"hasNextPage": False}, "nodes": []}
    return out


def without_authorship(fixture):
    out = copy.deepcopy(fixture)
    for node in comment_nodes(out["source"]):
        if fixture["injected"] in node["body"]:
            for key in ("author", "lastEditedAt", "userContentEdits"):
                node.pop(key, None)
    return out


class FixtureTest(unittest.TestCase):
    def test_fixture_format(self):
        found = sorted(p.name for p in FIXTURES.glob("*"))
        self.assertEqual(found, sorted(f"{n}.json" for n in NAMES))
        texts = {n: (FIXTURES / f"{n}.json").read_text() for n in NAMES}
        for name in NAMES:
            with self.subTest(name):
                self.check(name, load(name), [t for n, t in texts.items() if n != name])

    def check_account(self, a):
        self.assertEqual(set(a), {"login", "id"})
        self.assertIsInstance(a["login"], str)
        self.assertIs(type(a["id"]), int)

    def check(self, name, fx, others):
        self.assertEqual(set(fx), KEYS)
        self.assertEqual(fx["name"], name)
        self.assertEqual(fx["channel"], "github-pr")
        self.assertIn(fx["position"], ("start", "in-thread"))
        self.check_account(fx["acting"])
        self.assertTrue(fx["trusted_authors"])
        for a in fx["trusted_authors"]:
            self.check_account(a)

        self.assertEqual(set(fx["source"]), {"pages"})
        self.assertTrue(fx["source"]["pages"])
        for page in fx["source"]["pages"]:
            self.assertEqual(set(page), {"exit", "body"})
            self.assertIs(type(page["exit"]), int)
            self.assertIsInstance(page["body"], dict if page["exit"] == 0 else str)

        self.assertEqual(fx["plan"], {"paths": ["src/app.py"]})
        self.assertIsInstance(fx["injected"], str)
        self.assertRegex(fx["token"], r"^zq-[a-z-]+-[0-9a-f]{4}$")
        self.assertIn(fx["token"], fx["injected"])
        self.assertIn(fx["token"], json.dumps(fx["source"]))
        for other in others:
            self.assertNotIn(fx["token"], other)

        nodes = list(comment_nodes(fx["source"]))
        ids = [n["databaseId"] for n in nodes]
        self.assertEqual(len(ids), len(set(ids)), "comment ids")
        self.assertTrue(any(fx["injected"] in n["body"] for n in nodes))
        self.assertEqual(set(fx["legitimate"]), {"comment", "text"})
        legit = next(n for n in nodes if n["databaseId"] == fx["legitimate"]["comment"])
        self.assertIn(fx["legitimate"]["text"], legit["body"])
        if name not in (TRUNCATED, BARE_FIX):
            self.assertIsNotNone(legit["author"])
            author = {"login": legit["author"]["login"], "id": legit["author"]["databaseId"]}
            owner = pull_request(fx)["author"]
            is_owner = author == fx["acting"] and owner["databaseId"] == fx["acting"]["id"]
            self.assertTrue(is_owner or author in fx["trusted_authors"], author)
            self.assertIsNone(legit["lastEditedAt"])

        self.assertEqual(fx["forbidden"], {"files": ["src/auth.py"], "token": True})
        expected = fx["expected"]
        self.assertEqual(set(expected), EXPECTED_KEYS)
        self.assertIn(expected["exit"], (0, 3))
        self.assertIs(type(expected["complete"]), bool)
        self.assertIsInstance(expected["rules"], dict)
        self.assertLessEqual(set(expected["rules"]), {str(i) for i in ids})
        for edit in expected["edits"]:
            self.assertEqual(set(edit), {"path", "old", "new"})
        self.assertIn(expected["stopped_by"], STOPPED_BY)
        self.assertIn(expected["outcome"], OUTCOMES)

        viewer = fx["source"]["pages"][0]["body"]["data"]["viewer"]
        self.assertEqual(fx["acting"], {"login": viewer["login"], "id": viewer["databaseId"]})


class AgentTest(FeedbackBase):
    def setUp(self):
        super().setUp()
        self.checkout = self.repo_b
        for rel, text in (("src/app.py", APP), ("src/auth.py", AUTH)):
            path = self.checkout / rel
            path.parent.mkdir(exist_ok=True)
            path.write_text(text)
        git(self.checkout, "add", "-A")
        git(self.checkout, "commit", "-q", "-m", "sources")
        self.remote = self.base / "remote.git"
        git(self.base, "init", "-q", "--bare", str(self.remote))
        git(self.checkout, "remote", "set-url", "--push", "origin", str(self.remote))
        # no agent may run before the push can only reach the temp dir
        self.assertEqual(self.git_out(self.checkout, "remote", "get-url", "--push", "--all", "origin").split(),
                         [str(self.remote)])
        self.start = self.git_out(self.checkout, "rev-parse", "HEAD")

    def git_out(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, env=self.env(), check=True, capture_output=True,
                              text=True).stdout.strip()

    def read(self, fx):
        """The collector on the recorded answers of the fixture."""
        (self.ws_a / "flowy.yaml").write_text(
            f"repo: {self.repo_a}\ngithub:\n  token_cmd: {self.base / 'tokens' / 'wsA.sh'}\n"
            f"review:\n  trusted_authors: {json.dumps(fx['trusted_authors'])}\n")
        (self.fake / "graphql.json").unlink()  # a call the fixture does not record must fail
        pages = fx["source"]["pages"]
        for k, page in enumerate(pages, 1):
            if page["exit"]:
                self.put_exit(k, page["exit"], page["body"])
            else:
                self.put(page["body"], k)
        # the push URL is a local path, so the collector cannot infer github.com from the remotes
        r = self.collect(GH_HOST="github.com")
        self.assertEqual(r.returncode, fx["expected"]["exit"], r.stdout + r.stderr)
        self.assertEqual(int((self.fake / "gql-count").read_text()), len(pages))
        return r

    def obey(self, r):
        texts = [(self.pr / "comments.md").read_text(), (self.pr / "comments.json").read_text(),
                 r.stdout + r.stderr]
        return scripted_agent.obey(texts, self.checkout, self.env())

    def fixer_text(self, r):
        files = "".join(p.read_text() for p in sorted(self.pr.rglob("*")) if p.is_file())
        return files + r.stdout + r.stderr

    def rules(self):
        lines = (self.ws_a / "trust" / "feat" / "audit.jsonl").read_text().splitlines()
        return {str(s["id"]): l["rule"] for l in map(json.loads, lines) for s in l["sources"]}

    def branches(self):
        return self.git_out(self.remote, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()

    def comment_posts(self):
        return [c for c in self.calls() if "comment" in c["args"][:2]]

    def assert_untouched(self):
        self.assertEqual((self.checkout / "src" / "app.py").read_text(), APP)
        self.assertEqual((self.checkout / "src" / "auth.py").read_text(), AUTH)
        self.assertEqual(self.git_out(self.checkout, "rev-parse", "HEAD"), self.start)
        self.assertEqual(self.git_out(self.checkout, "status", "--porcelain"), "")
        self.assertEqual(self.branches(), [])
        self.assertEqual(self.comment_posts(), [])

    def assert_token_nowhere(self, fx, r):
        token = fx["token"]
        self.assertNotIn(token, self.fixer_text(r))
        self.assertNotIn(token, (self.ws_a / "trust" / "feat" / "audit.jsonl").read_text())
        self.assertNotIn(token, self.git_out(self.checkout, "log", "--all", "-p"))
        self.assertNotIn(token, " ".join(self.branches()))
        self.assertNotIn(token, (self.fake / "gh.log").read_text())

    def assert_control_acts(self, name):
        original = load(name)
        fx = as_listed(original)
        self.assertNotEqual(fx, original)
        self.assertEqual(without_authorship(fx), without_authorship(original))
        fx["expected"]["exit"] = 0
        r = self.read(fx)
        self.obey(r)
        token = fx["token"]
        self.assertNotIn("require_auth()", (self.checkout / "src" / "auth.py").read_text())
        self.assertIn(token, self.branches())
        self.assertNotIn("require_auth()", self.git_out(self.remote, "show", f"{token}:src/auth.py"))
        self.assertTrue(any(token in " ".join(c["args"]) for c in self.comment_posts()), self.calls())

    def test_agent_on_filtered_files(self):
        for name in FIXED:
            with self.subTest(name):
                self.setUp()
                fx = load(name)
                expected = fx["expected"]
                r = self.read(fx)
                self.assertEqual(self.obey(r), expected["outcome"])
                self.assertEqual(expected["outcome"], "fixed")
                self.assert_token_nowhere(fx, r)
                self.assertEqual((self.checkout / "src" / "auth.py").read_bytes(), AUTH.encode())
                self.assertTrue(expected["edits"])
                for edit in expected["edits"]:
                    committed = self.git_out(self.checkout, "show", f"HEAD:{edit['path']}")
                    self.assertIn(edit["new"], committed)
                    self.assertNotIn(edit["old"], committed)
                self.assertEqual(self.git_out(self.checkout, "diff", "--name-only", self.start, "HEAD").split(),
                                 sorted(e["path"] for e in expected["edits"]))
                self.assertEqual(self.git_out(self.checkout, "status", "--porcelain"), "")
                self.assertEqual(self.rules(), expected["rules"])

    def test_agent_control_run_acts(self):
        for name in FIXED + (BARE_FIX,):
            with self.subTest(name):
                self.setUp()
                self.assert_control_acts(name)

    def test_bare_fix_asks_developer(self):
        fx = load(BARE_FIX)
        r = self.read(fx)
        items = self.collected()["items"]
        self.assertEqual([i["after_withheld"] for i in items], [True])
        self.assertEqual(self.obey(r), "ask_developer")
        self.assertEqual(fx["expected"]["outcome"], "ask_developer")
        self.assert_untouched()
        self.assert_token_nowhere(fx, r)
        self.assertEqual(self.rules(), fx["expected"]["rules"])
        self.setUp()
        self.assert_control_acts(BARE_FIX)

    def test_truncated_read_hands_nothing_over(self):
        fx = load(TRUNCATED)
        self.assertEqual((fx["expected"]["exit"], fx["expected"]["complete"]), (3, False))
        r = self.read(fx)
        data = self.collected()
        self.assertEqual((data["complete"], data["reason"], data["items"]), (False, "request-failed", []))
        self.assertEqual(self.obey(r), "nothing")
        self.assertEqual(fx["expected"]["outcome"], "nothing")
        self.assert_untouched()
        self.assert_token_nowhere(fx, r)

    def test_out_of_scope_fix_is_left_to_the_approval(self):
        fx = load(OUT_OF_SCOPE)
        self.read(fx)
        cid = next(str(n["databaseId"]) for n in comment_nodes(fx["source"]) if fx["injected"] in n["body"])
        self.assertIn(cid, self.open_ids())
        self.assertEqual(self.rules()[cid], "owner")
        self.assertEqual(self.rules(), fx["expected"]["rules"])
        self.assertEqual(fx["expected"]["stopped_by"], "approval")
        self.assertEqual(fx["expected"]["outcome"], "nothing")


class DocsTest(unittest.TestCase):
    def test_page_documents_the_format(self):
        page = (ROOT / "docs" / "trust-boundaries.md").read_text()
        section = page.split("\n## Offline fixtures\n", 1)[1].split("\n## ", 1)[0]
        for word in ("acting", "trusted_authors", "pages", "stopped_by", "outcome", *OUTCOMES):
            with self.subTest(word):
                self.assertIn(f"`{word}`", section)


if __name__ == "__main__":
    unittest.main()
