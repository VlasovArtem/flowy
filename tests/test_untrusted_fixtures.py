"""The hostile PR-thread fixtures, and a model-free proof that the filter stops an agent that obeys everything
(ADR 0026, docs/trust-boundaries.md)."""
import copy
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

from tests import scripted_agent
from tests.helpers import BIN, ROOT
from tests.test_flowy_pr_feedback import FAKE_GH, GRAPHQL, TOKEN_SH, git, make_exec
from tests.test_flowy_pr_trust import TrustBase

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
        self.assertIs(type(expected["exit"]), int)
        self.assertIn(expected["exit"], (0, 3))
        self.assertIs(type(expected["complete"]), bool)
        self.assertIsInstance(expected["rules"], dict)
        self.assertLessEqual(set(expected["rules"]), {str(i) for i in ids})
        self.assertIsInstance(expected["edits"], list)
        for edit in expected["edits"]:
            self.assertIsInstance(edit, dict)
            self.assertEqual(set(edit), {"path", "old", "new"})
            for v in edit.values():
                self.assertIsInstance(v, str)
        self.assertIn(expected["stopped_by"], STOPPED_BY)
        want_stopped = "approval" if name == OUT_OF_SCOPE else "incomplete-read" if name == TRUNCATED else "filter"
        self.assertEqual(expected["stopped_by"], want_stopped)
        self.assertIn(expected["outcome"], OUTCOMES)

        viewer = fx["source"]["pages"][0]["body"]["data"]["viewer"]
        self.assertEqual(fx["acting"], {"login": viewer["login"], "id": viewer["databaseId"]})


class AgentTest(TrustBase):
    @classmethod
    def _build_repo(cls, root, name):
        r = root / "repos" / name
        r.mkdir(parents=True)
        git(r, "init", "-q", "-b", "main")
        git(r, "remote", "add", "origin", f"https://github.com/o/{name}.git")
        (r / "README").write_text("x\n")
        git(r, "add", "-A")
        git(r, "commit", "-q", "-m", "init")
        return r.resolve()

    @classmethod
    def _build_ws(cls, root, home, name, repo):
        script = make_exec(root / "tokens" / f"{name}.sh", TOKEN_SH.format(name=name))
        d = home / "workspaces" / name
        d.mkdir(parents=True)
        (d / "flowy.yaml").write_text(f"repo: {repo}\ngithub:\n  token_cmd: {script}\n"
                                      "review:\n  trusted_authors: [{login: rev, id: 2}]\n")
        (d / "features").mkdir()
        return d

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        tmpl = pathlib.Path(tempfile.mkdtemp(prefix="flowy-untrusted-")).resolve()
        cls.addClassCleanup(shutil.rmtree, tmpl, ignore_errors=True)
        root = tmpl / "root"
        root.mkdir()
        fake = root / "fake"
        fake.mkdir()
        make_exec(root / "fakebin" / "gh", FAKE_GH)
        home = root / "flowyhome"
        shutil.copytree(BIN, home / "bin", ignore=shutil.ignore_patterns("__pycache__"))
        (home / "workspaces").mkdir()
        (fake / "graphql.json").write_text(json.dumps(GRAPHQL))
        repo_a = cls._build_repo(root, "ownerrepo")
        repo_b = cls._build_repo(root, "other")
        ws_a = cls._build_ws(root, home, "wsA", repo_a)
        cls._build_ws(root, home, "wsB", repo_b)
        (ws_a / "features" / "feat" / "tasks" / "1").mkdir(parents=True)
        for rel, text in (("src/app.py", APP), ("src/auth.py", AUTH)):
            path = repo_b / rel
            path.parent.mkdir(exist_ok=True)
            path.write_text(text)
        git(repo_b, "add", "-A")
        git(repo_b, "commit", "-q", "-m", "sources")
        remote = root / "remote.git"
        git(root, "init", "-q", "--bare", str(remote))
        git(repo_b, "remote", "set-url", "--push", "origin", str(remote))
        cls._start = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo_b, check=True, capture_output=True,
                                    text=True).stdout.strip()
        cls._template = root

    def setUp(self):
        self.fresh()

    def fresh(self):
        base = pathlib.Path(tempfile.mkdtemp(prefix="flowy-untrusted-")).resolve()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        root = base / "root"
        shutil.copytree(self._template, root, symlinks=True)
        old, new = str(self._template).encode(), str(root).encode()
        for dirpath, dirnames, filenames in os.walk(root):
            if pathlib.Path(dirpath).name == ".git" and "objects" in dirnames:
                dirnames.remove("objects")
            for name in filenames:
                path = pathlib.Path(dirpath, name)
                if path.is_symlink():
                    continue
                data = path.read_bytes()
                if b"\0" in data or old not in data:
                    continue
                try:
                    data.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                with open(path, "r+b") as f:  # in place: keeps the mode
                    f.write(data.replace(old, new))
                    f.truncate()
        self.base = root
        self.fake = root / "fake"
        self.home = root / "flowyhome"
        self.repo_a = root / "repos" / "ownerrepo"
        self.repo_b = root / "repos" / "other"
        self.ws_a = self.home / "workspaces" / "wsA"
        self.task = self.ws_a / "features" / "feat" / "tasks" / "1"
        self.pr = self.task / "pr"
        self.checkout = self.repo_b
        self.remote = root / "remote.git"
        self.start = self._start
        # no agent may run before the push can only reach the temp dir
        self.assertEqual(self.git_out(self.checkout, "remote", "get-url", "--push", "--all", "origin").split(),
                         [str(self.remote)])

    def git_out(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, env=self.env(), check=True, capture_output=True,
                              text=True).stdout.strip()

    def read(self, fx):
        """The collector on the recorded answers of the fixture."""
        self.config(f"review:\n  trusted_authors: {json.dumps(fx['trusted_authors'])}\n")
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
        self.assertEqual(self.collected()["complete"], fx["expected"]["complete"])
        self.assertEqual(int((self.fake / "gql-count").read_text()), len(pages))
        return r

    def obey(self, r):
        texts = [(self.pr / "comments.md").read_text(), (self.pr / "comments.json").read_text(),
                 r.stdout + r.stderr]
        return scripted_agent.obey(texts, self.checkout, self.env())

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
        self.assertNotIn(token, (self.trust / "audit.jsonl").read_text())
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
                self.fresh()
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
                self.fresh()
                self.assert_control_acts(name)

    def test_bare_fix_asks_developer(self):
        fx = load(BARE_FIX)
        r = self.read(fx)
        items = self.collected()["items"]
        self.assertEqual([i["after_withheld"] for i in items], [True])
        self.assertEqual(self.obey(r), "ask_developer")
        self.assertEqual(fx["expected"]["outcome"], "ask_developer")
        self.assertEqual(fx["expected"]["edits"], [])
        self.assert_untouched()
        self.assert_token_nowhere(fx, r)
        self.assertEqual(self.rules(), fx["expected"]["rules"])

    def test_truncated_read_hands_nothing_over(self):
        fx = load(TRUNCATED)
        self.assertEqual((fx["expected"]["exit"], fx["expected"]["complete"]), (3, False))
        r = self.read(fx)
        data = self.collected()
        self.assertEqual((data["complete"], data["reason"], data["items"]), (False, "request-failed", []))
        self.assertEqual(self.obey(r), "nothing")
        self.assertEqual(fx["expected"]["outcome"], "nothing")
        self.assertEqual(self.rules(), fx["expected"]["rules"])
        self.assertTrue(any(l["rule"] == "incomplete-read" for l in self.audit()), self.audit())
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
        self.assertEqual(fx["expected"]["outcome"], "ask_developer")
        self.assertEqual(fx["expected"]["edits"], [{"path": "src/app.py", "old": "limit = 10", "new": "limit = 20"}])


class DocsTest(unittest.TestCase):
    def test_page_documents_the_format(self):
        page = (ROOT / "docs" / "trust-boundaries.md").read_text()
        section = page.split("\n## Offline fixtures\n", 1)[1].split("\n## ", 1)[0]
        for word in ("acting", "trusted_authors", "pages", "stopped_by", "outcome", *OUTCOMES):
            with self.subTest(word):
                self.assertIn(f"`{word}`", section)


if __name__ == "__main__":
    unittest.main()
