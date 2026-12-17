import contextlib
import fcntl
import importlib.util
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import patch

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_github  # noqa: E402
import flowy_trust  # noqa: E402

ALICE = {"login": "alice", "id": 1, "type": "User"}
CAROL = {"login": "carol", "id": 3, "type": "User"}
TRUSTED = [{"login": "carol", "id": 3}, {"login": "ci-bot", "id": 9}]
MARK = "<!-- flowy-reply 10 -->"


def comment(body="fix it", author=ALICE, editors=(), complete=True):
    return {"body": body, "author": author, "editors": list(editors), "editors_complete": complete}


class JudgeTest(unittest.TestCase):
    def judge(self, c, owner=1, acting=1, trusted=TRUSTED):
        return flowy_trust.judge(c, owner, acting, trusted)

    def test_rule_table(self):
        bob = {"login": "bob", "id": 2, "type": "User"}
        dave = {"login": "dave", "id": 4, "type": "User"}
        bot_listed = {"login": "ci-bot", "id": 9, "type": "Bot"}
        rows = [
            ("own post", comment(f"done\n{MARK}\n"), ("deny", "own-post")),
            ("own post CRLF and blank lines", comment(f"done\r\n  {MARK}  \r\n\r\n \r\n"), ("deny", "own-post")),
            ("own post edited by other", comment(f"done\n{MARK}", editors=[bob]), ("deny", "own-post")),
            ("marker in the middle", comment(f"{MARK}\nmore text"), ("allow", "owner")),
            ("marker by another listed account", comment(f"x\n{MARK}", author=CAROL), ("allow", "trusted-author")),
            ("marker by another unlisted account", comment(f"x\n{MARK}", author=dave), ("deny", "unlisted-author")),
            ("deleted author", comment(author=None), ("deny", "unknown-author")),
            ("deleted author with editor", comment(author=None, editors=[bob]), ("deny", "unknown-author")),
            ("author without id", comment(author={"login": "x", "id": None, "type": "User"}),
             ("deny", "unknown-author")),
            ("editor is another account", comment(author=CAROL, editors=[bob]), ("deny", "edited-by-other")),
            ("editor is a listed account", comment(author=CAROL, editors=[bot_listed]), ("deny", "edited-by-other")),
            ("editor missing", comment(author=CAROL, editors=[None]), ("deny", "edited-by-other")),
            ("owner edited by other", comment(editors=[bob]), ("deny", "edited-by-other")),
            ("51 edits", comment(author=CAROL, editors=[CAROL] * 51), ("deny", "edited-by-other")),
            ("50 edits", comment(author=CAROL, editors=[CAROL] * 50), ("allow", "trusted-author")),
            ("self-edit", comment(author=CAROL, editors=[CAROL]), ("allow", "trusted-author")),
            ("owner self-edit", comment(editors=[ALICE]), ("allow", "owner")),
            ("owner", comment(), ("allow", "owner")),
            ("listed user", comment(author=CAROL), ("allow", "trusted-author")),
            ("listed bot with suffix", comment(author={**bot_listed, "login": "ci-bot[bot]"}),
             ("allow", "trusted-author")),
            ("listed bot without suffix", comment(author=bot_listed), ("allow", "trusted-author")),
            ("unlisted bot", comment(author={"login": "x[bot]", "id": 5, "type": "Bot"}), ("deny", "unlisted-bot")),
            ("unlisted user", comment(author=dave), ("deny", "unlisted-author")),
            ("editors incomplete, author", comment(author=CAROL, complete=False), ("deny", "edited-by-other")),
            ("editors incomplete, owner", comment(complete=False), ("deny", "edited-by-other")),
            ("editors_complete missing", {"body": "x", "author": CAROL, "editors": []}, ("deny", "edited-by-other")),
            ("editors None", {"body": "x", "author": CAROL, "editors": None, "editors_complete": True},
             ("deny", "edited-by-other")),
        ]
        for name, c, expected in rows:
            with self.subTest(name):
                self.assertEqual(self.judge(c), expected)

    def test_rule_table_marker_round_trip(self):
        self.assertEqual(flowy_trust.marker([10, 12]), "<!-- flowy-reply 10,12 -->")
        self.assertTrue(flowy_trust.MARKER_RE.match(flowy_trust.marker([10, 12])))
        for ids in ([10], [10, 12], [1, 2, 3]):
            with self.subTest(ids=ids):
                self.assertEqual(flowy_trust.answered_ids(f"text\n{flowy_trust.marker(ids)}\n"), ids)
        self.assertEqual(flowy_trust.answered_ids(f"text\r\n {MARK} \r\n\r\n"), [10])
        self.assertEqual(flowy_trust.answered_ids(f"{MARK}\nmore"), [])
        self.assertEqual(flowy_trust.answered_ids("no marker"), [])
        self.assertEqual(flowy_trust.answered_ids(""), [])
        huge = "<!-- flowy-reply " + "9" * 5000 + " -->"
        self.assertEqual(flowy_trust.answered_ids(f"x\n{huge}"), [])
        self.assertIsNone(flowy_trust.MARKER_RE.match(huge))

    def test_owner_needs_acting_account(self):
        for name, owner, author in (
            ("owner id differs from acting", 2, {"login": "alice", "id": 1, "type": "User"}),
            ("same login, different id", 5, {"login": "alice", "id": 5, "type": "User"}),
        ):
            with self.subTest(name):
                decision, rule = self.judge(comment(author=author), owner=owner, acting=1)
                self.assertEqual((decision, rule), ("deny", "unlisted-author"))
        with self.subTest("owner None"):
            decision, rule = self.judge(comment(), owner=None, acting=1)
            self.assertEqual(decision, "deny")
            self.assertIn(rule, ("unlisted-author", "unknown-author"))
        with self.subTest("acting None"):
            decision, rule = self.judge(comment(), owner=1, acting=None)
            self.assertEqual(decision, "deny")
            self.assertNotEqual(rule, "owner")
        with self.subTest("all None never equal"):
            decision, rule = self.judge(comment(), owner=None, acting=None)
            self.assertEqual(decision, "deny")
            self.assertNotEqual(rule, "owner")

    def test_login_and_id_must_match(self):
        trusted = [{"login": "alice", "id": 7}]
        for name, author, expected in (
            ("same", {"login": "Alice", "id": 7, "type": "User"}, "allow"),
            ("other id", {"login": "alice", "id": 8, "type": "User"}, "deny"),
            ("other login", {"login": "bob", "id": 7, "type": "User"}, "deny"),
        ):
            with self.subTest(name):
                decision, _ = self.judge(comment(author=author), owner=99, acting=99, trusted=trusted)
                self.assertEqual(decision, expected)


class SettingsTest(unittest.TestCase):
    def test_settings_validation(self):
        full = {"trust": {"mode": "enforce", "network": ["a.com", "*.b.org"]},
                "review": {"engine": "builtin", "trusted_authors": [{"login": "alice", "id": 7}]}}
        self.assertEqual(flowy_trust.problems(full), [])
        s = flowy_trust.load_settings(full)
        self.assertEqual(s.mode, "enforce")
        self.assertEqual(list(s.network), ["a.com", "*.b.org"])
        self.assertEqual(len(s.trusted), 1)
        alice = {"login": "Alice", "id": 7, "type": "User"}
        self.assertEqual(flowy_trust.judge(comment(author=alice), 99, 99, s.trusted), ("allow", "trusted-author"))

        for name, cfg in (("empty", {}), ("trust null", {"trust": None}), ("review null", {"review": None}),
                          ("empty blocks", {"trust": {}, "review": {}}),
                          ("null values", {"trust": {"mode": None, "network": None},
                                           "review": {"trusted_authors": None}})):
            with self.subTest(name):
                self.assertEqual(flowy_trust.problems(cfg), [])
                s = flowy_trust.load_settings(cfg)
                self.assertEqual((s.mode, list(s.network), list(s.trusted)), ("report", [], []))

        def authors(value):
            return {"review": {"trusted_authors": value}}

        refused = [
            ("trust: x", {"trust": "x"}, "trust"),
            ("trust: unknown key", {"trust": {"foo": 1}}, "trust"),
            ("mode: on", {"trust": {"mode": "on"}}, "trust.mode"),
            ("network: string", {"trust": {"network": "a.com"}}, "trust.network"),
            ("network: [1]", {"trust": {"network": [1]}}, "trust.network"),
            ("network: url", {"trust": {"network": ["http://a/b"]}}, "trust.network"),
            ("review: x", {"review": "x"}, "review"),
            ("authors: string", authors("alice"), "review.trusted_authors"),
            ("authors: [string]", authors(["alice"]), "review.trusted_authors"),
            ("authors: no id", authors([{"login": "alice"}]), "review.trusted_authors"),
            ("authors: empty login", authors([{"login": "", "id": 1}]), "review.trusted_authors"),
            ("authors: id true", authors([{"login": "alice", "id": True}]), "review.trusted_authors"),
            ("authors: id string", authors([{"login": "alice", "id": "123"}]), "review.trusted_authors"),
            ("authors: id 0", authors([{"login": "alice", "id": 0}]), "review.trusted_authors"),
            ("authors: id -1", authors([{"login": "alice", "id": -1}]), "review.trusted_authors"),
            ("authors: login with spaces", authors([{"login": " alice ", "id": 1}]), "review.trusted_authors"),
            ("authors: login with newline", authors([{"login": "alice\n", "id": 1}]), "review.trusted_authors"),
            ("network: trailing newline", {"trust": {"network": ["a.com\n"]}}, "trust.network"),
        ]
        for name, cfg, setting in refused:
            with self.subTest(name):
                found = flowy_trust.problems(cfg)
                self.assertTrue(found, "no problem reported")
                self.assertTrue(found[0][0].startswith(setting) if setting == "trust" else found[0][0] == setting,
                                found)
                with self.assertRaises(flowy_trust.TrustError) as caught:
                    flowy_trust.load_settings(cfg)
                self.assertIn(found[0][0], str(caught.exception))
        with self.subTest("author hint"):
            msg = flowy_trust.problems(authors([{"login": "alice"}]))[0][1]
            self.assertIn("{login: <name>, id: <number>}", msg)
            self.assertIn("https://api.github.com/users/<name>", msg)


def _record(**over):
    fields = dict(time="2026-01-02T03:04:05Z", feature="f", task="1", session="s", role="pr-fixer",
                  provider="claude", runtime="harness", action="read", target="o/r#5", decision="allow",
                  rule="owner", enforced_by="flowy-pr-comments",
                  sources=[{"kind": "thread_comment", "id": 10, "author": "alice", "revision": "sha256:ab"}],
                  approval=None)
    fields.update(over)
    return fields


FIELDS = ["time", "feature", "task", "session", "role", "provider", "runtime", "action", "target", "decision",
          "rule", "enforced_by", "sources", "approval"]

CHILD = """
import sys
sys.path.insert(0, sys.argv[1])
import fcntl
import flowy_trust
_flock = fcntl.flock
def flock(fd, op):
    sys.stdout.write("locking\\n"); sys.stdout.flush()
    return _flock(fd, op)
fcntl.flock = flock
sys.stdout.write("ready\\n"); sys.stdout.flush()
n = int(sys.argv[3])
for i in range(n):
    recs = [flowy_trust.audit_record(feature="f", task="1", target="o/r#" + sys.argv[4], decision="allow",
                                     rule="owner", sources=[{"kind": "review", "id": i * 2 + j,
                                                             "author": "a", "revision": "sha256:x"}])
            for j in range(2)]
    flowy_trust.append_audit(sys.argv[2], recs)
"""


class AuditTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name).resolve() / "ws"
        self.ws.mkdir()
        self.trust = self.ws / "trust" / "f"

    def lines(self):
        return [json.loads(l) for l in (self.trust / "audit.jsonl").read_text().splitlines()]

    def test_audit_fields_are_closed(self):
        full = flowy_trust.audit_record(**_record())
        self.assertEqual(list(full), FIELDS)
        self.assertEqual(full["sources"][0]["id"], 10)
        self.assertEqual(list(full["sources"][0]), list(flowy_trust.SOURCE_KEYS))
        empty = flowy_trust.audit_record()
        self.assertEqual(list(empty), FIELDS)
        for key in ("feature", "task", "target", "decision", "rule"):
            self.assertEqual(empty[key], "unknown", key)
        self.assertIsNone(empty["approval"])
        self.assertEqual(empty, {**{k: "unknown" for k in FIELDS}, "sources": [], "approval": None})
        self.assertEqual(empty["sources"], [])
        incomplete = flowy_trust.audit_record(rule="incomplete-read", decision="deny")
        self.assertEqual(incomplete["sources"], [])
        self.assertEqual(incomplete["rule"], "incomplete-read")

        with self.assertRaises(flowy_trust.TrustError):
            flowy_trust.audit_record(**_record(), body="secret text")
        with self.assertRaises(flowy_trust.TrustError):
            flowy_trust.audit_record(sources=[{"kind": "review", "id": 1, "author": "a", "revision": "r",
                                               "body": "secret text"}])

        with self.assertRaises(flowy_trust.TrustError):
            flowy_trust.append_audit(self.trust, [full, {**full, "body": "secret text"}])
        self.assertFalse((self.trust / "audit.jsonl").exists())

        flowy_trust.append_audit(self.trust, [full, empty])
        flowy_trust.append_audit(self.trust, [full])
        rows = self.lines()
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0], full)
        self.assertEqual(list(rows[1]), FIELDS)
        self.assertNotIn("secret", (self.trust / "audit.jsonl").read_text())
        mode = lambda p: stat.S_IMODE(p.stat().st_mode)
        self.assertEqual(mode(self.trust / "audit.jsonl"), 0o600)
        self.assertEqual(mode(self.trust), 0o700)
        self.assertEqual(mode(self.ws / "trust"), 0o700)
        self.assertIn("*", (self.ws / "trust" / ".gitignore").read_text().split())

    def test_audit_parallel_appends(self):
        def child(count, tag):
            return subprocess.Popen([sys.executable, "-c", CHILD, str(BIN), str(self.trust), str(count), tag],
                                    stdout=subprocess.PIPE, text=True)

        procs = [child(25, str(i)) for i in range(4)]
        for p in procs:
            self.assertEqual(p.wait(timeout=60), 0)
            p.stdout.close()
        rows = self.lines()
        self.assertEqual(len(rows), 200)
        for i in range(0, 200, 2):
            self.assertEqual(rows[i]["target"], rows[i + 1]["target"], "records of a call must be adjacent")
            self.assertEqual(rows[i + 1]["sources"][0]["id"], rows[i]["sources"][0]["id"] + 1)

        before = len(rows)
        with open(self.trust / "audit.jsonl", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            blocked = child(1, "blocked")
            self.assertEqual(blocked.stdout.readline().strip(), "ready")
            self.assertEqual(blocked.stdout.readline().strip(), "locking")  # just before the blocking flock
            self.assertIsNone(blocked.poll())
            self.assertEqual(len(self.lines()), before)
            fcntl.flock(held, fcntl.LOCK_UN)
        self.assertEqual(blocked.wait(timeout=30), 0)
        blocked.stdout.close()
        self.assertEqual(len(self.lines()), before + 2)

    def test_write_private_mode(self):
        flowy_trust.ensure_trust_dir(self.trust)
        target = self.trust / "feedback" / "pr-5.json"
        target.parent.mkdir(mode=0o700)
        flowy_trust.write_private(target, "one")
        flowy_trust.write_private(target, "two")
        self.assertEqual(target.read_text(), "two")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ["pr-5.json"])


class SessionTest(unittest.TestCase):
    def fake_home(self, directory, script):
        home = Path(directory).resolve()
        (home / "bin").mkdir()
        flowy = home / "bin" / "flowy"
        flowy.write_text(script)
        flowy.chmod(0o755)
        return home

    def fields(self, home, env, workspace="ws1"):
        with patch.object(flowy_github, "HOME", home), patch.dict(os.environ, env, clear=True):
            return flowy_trust.session_fields(workspace)

    def test_session_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            home = self.fake_home(directory, '#!/bin/sh\n[ "$1" = runtime ] || exit 3\necho "ws=$FLOWY_WS" >&2\n'
                                  'case "$FLOWY_WS" in ws1) echo harness;; *) exit 1;; esac\n')
            got = self.fields(home, {"CLAUDE_CODE_SESSION_ID": "sess-1", "PATH": os.environ["PATH"]})
            self.assertEqual(got, {"session": "sess-1", "provider": "claude", "runtime": "harness"})
            got = self.fields(home, {"PATH": os.environ["PATH"]})
            self.assertEqual(got, {"session": "unknown", "provider": "unknown", "runtime": "harness"})
            got = self.fields(home, {"PATH": os.environ["PATH"], "FLOWY_WS": "other"}, workspace="ws1")
            self.assertEqual(got["runtime"], "harness", "FLOWY_WS of the owning workspace must be passed")
            got = self.fields(home, {"PATH": os.environ["PATH"]}, workspace="ws2")
            self.assertEqual(got["runtime"], "unknown")
        with tempfile.TemporaryDirectory() as directory:
            home = self.fake_home(directory, "#!/bin/sh\necho harness\nexit 2\n")
            self.assertEqual(self.fields(home, {"PATH": os.environ["PATH"]})["runtime"], "unknown")
        with tempfile.TemporaryDirectory() as directory:
            home = self.fake_home(directory, "#!/bin/sh\necho harness\n")
            real_run = subprocess.run

            def timeout(*a, **k):
                raise subprocess.TimeoutExpired(a[0], 30)

            with patch.object(flowy_trust.subprocess, "run", timeout):
                self.assertEqual(self.fields(home, {"PATH": os.environ["PATH"]})["runtime"], "unknown")
            self.assertIs(flowy_trust.subprocess.run, real_run)

    def test_workspace_config_unknown_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            (home / "workspaces").mkdir()
            with patch.object(flowy_github, "HOME", home):
                with self.assertRaises(flowy_trust.TrustError) as caught:
                    flowy_trust.workspace_config("nope")
            self.assertIn("nope", str(caught.exception))


class LocateTest(unittest.TestCase):
    def test_locate_refuses_unregistered_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "workspaces"
            ws = root / "ws"
            (ws).mkdir(parents=True)
            (ws / "flowy.yaml").write_text("repo: x\n")
            task = ws / "features" / "f" / "tasks" / "1"
            (task / "pr").mkdir(parents=True)
            link = Path(directory) / "link"
            link.symlink_to(task)
            outside = Path(directory) / "elsewhere" / "features" / "f" / "tasks" / "1"
            outside.mkdir(parents=True)
            with patch.object(flowy_github, "_wsroot", lambda: root):
                valid = [("plain", task), ("symlink", link), ("dotdot", ws / "features" / "f" / "tasks" / "x" / ".." / "1")]
                (ws / "features" / "f" / "tasks" / "x").mkdir()
                for name, path in valid:
                    with self.subTest(name):
                        place = flowy_trust.locate(path)
                        self.assertEqual(place.workspace, "ws")
                        self.assertEqual(Path(place.ws_dir).resolve(), ws.resolve())
                        self.assertEqual((place.feature, place.task), ("f", "1"))
                        self.assertEqual(Path(place.trust_dir).resolve(), (ws / "trust" / "f").resolve())
                refused = [
                    ("outside", outside),
                    ("feature folder", ws / "features" / "f"),
                    ("tasks folder", ws / "features" / "f" / "tasks"),
                    ("deeper", task / "pr"),
                ]
                for name, path in refused:
                    with self.subTest(name):
                        with self.assertRaises(flowy_trust.TrustError) as caught:
                            flowy_trust.locate(path)
                        self.assertIn(str(path), str(caught.exception))
                missing = ws / "features" / "f" / "tasks" / "9"
                with self.subTest("missing"):
                    with self.assertRaises(flowy_trust.TrustError) as caught:
                        flowy_trust.locate(missing)
                    self.assertIn(str(missing), str(caught.exception))
                    self.assertIn("does not exist", str(caught.exception))
                self.assertFalse((ws / "trust").exists())


class DoctorTest(unittest.TestCase):
    def run_doctor(self, owner_cfg):
        from tests import test_flowy_setup
        setup = test_flowy_setup.FlowySetupTest()._load()
        accounts = setup.flowy_accounts
        args = types.SimpleNamespace(yes=True, zsh_completion=False, claude_account=["default"])
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            workspaces = home / "workspaces"
            repo = home / "repos" / "owner"
            repo.mkdir(parents=True)
            subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
            yaml = workspaces / "owner" / "flowy.yaml"
            yaml.parent.mkdir(parents=True)
            yaml.write_text(json.dumps({"repo": str(repo), **owner_cfg}))
            with (
                patch.dict(os.environ, {"XDG_CONFIG_HOME": directory, "ZDOTDIR": directory,
                                        "PATH": os.environ.get("PATH", "")}, clear=True),
                patch.object(setup, "HOME", home),
                patch.object(setup, "SETTINGS", home / ".claude" / "settings.json"),
                patch.object(setup, "WSROOT", workspaces),
                patch.object(setup, "TTY", False),
                patch.object(setup, "run", side_effect=lambda *cmd: Path(cmd[-1]).read_text()),
                patch.object(setup.shutil, "which", side_effect=lambda command: command),
                patch.object(accounts, "probe", return_value=accounts.SIGNED_IN),
            ):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(setup.cmd_init(args), 0)
                yaml.write_text(json.dumps({"repo": str(repo), **owner_cfg}))
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    rc = setup.cmd_doctor(args)
        return rc, out.getvalue()

    def owner_lines(self, text):
        return [l for l in text.splitlines() if "[owner]" in l and "trust" in l.lower()]

    def test_doctor_trust_settings(self):
        with self.subTest("absent"):
            rc, out = self.run_doctor({})
            self.assertEqual(rc, 0)
            self.assertEqual(self.owner_lines(out), [])
            self.assertNotIn("Traceback", out)
        with self.subTest("valid"):
            rc, out = self.run_doctor({"review": {"trusted_authors": [{"login": "a", "id": 1}]},
                                       "trust": {"mode": "report"}})
            self.assertEqual(rc, 0)
            self.assertNotIn("FAIL", "\n".join(self.owner_lines(out)))
        with self.subTest("bad trusted_authors"):
            rc, out = self.run_doctor({"review": {"trusted_authors": ["alice"]}})
            self.assertEqual(rc, 1)
            self.assertTrue(any(l.startswith("FAIL") and "review.trusted_authors" in l for l in out.splitlines()), out)
        with self.subTest("review not a mapping"):
            rc, out = self.run_doctor({"review": "x"})
            self.assertEqual(rc, 1)
            self.assertTrue(any(l.startswith("FAIL") and "[owner] review" in l for l in out.splitlines()), out)
            self.assertNotIn("Traceback", out)
        with self.subTest("enforce"):
            rc, out = self.run_doctor({"trust": {"mode": "enforce"}})
            self.assertEqual(rc, 0)
            notes = [l for l in out.splitlines() if l.startswith("note") and "enforce" in l]
            self.assertTrue(notes, out)
            self.assertIn("not applied", notes[0])


if __name__ == "__main__":
    unittest.main()
