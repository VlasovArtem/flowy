"""flowy away: the grant file, its checks, the budget and the CLI (task 1 of 872; ADR 0073)."""
import contextlib
import datetime as dt
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN, register_workspace

if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
import flowy_approval  # noqa: E402
import flowy_away  # noqa: E402

FIELDS = ("id", "created", "expires", "workspace", "scopes", "budget_usd", "cost_baseline", "leader",
          "rules_added", "approvals")


def parse(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def snapshot(ws, rel, usd, text=None):
    p = pathlib.Path(ws) / "features" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if text is None:
        text = json.dumps({"step": "implement", "session_id": p.stem, "models": {"m": {"usd": usd}}})
    p.write_text(text)


class AwayBase(unittest.TestCase):
    """Temp HOME, workspace and the in-process runner; holds no test of its own."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = pathlib.Path(tmp.name).resolve()
        self.home = base / "home"
        self.home.mkdir()
        self.ws = base / "ws"
        (self.ws / "features").mkdir(parents=True)
        self.other = base / "other"
        self.other.mkdir()
        (self.ws / "flowy.yaml").write_text("name: ws\n")
        name = register_workspace(self, self.ws)
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home), "PATH": os.environ["PATH"],
                                               "FLOWY_CONFIG_WS": name}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.grant_file = self.home / ".config" / "flowy" / "away.json"

    def run_main(self, *argv, tty=True, answer="yes"):
        """flowy_away.main(argv) in process; returns (code, stdout, stderr, the input mock)."""
        out, err = io.StringIO(), io.StringIO()
        self.out = out  # a callable `answer` can read what was printed before the prompt
        side = answer if isinstance(answer, BaseException) or callable(answer) else [answer]
        with mock.patch("sys.stdin.isatty", return_value=tty), \
                mock.patch("builtins.input", side_effect=side) as inp, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = flowy_away.main(list(argv))
            except SystemExit as e:  # argparse's own exit
                code = e.code if isinstance(e.code, int) else 1
        return code, out.getvalue(), err.getvalue(), inp

    def on(self, *extra, **kw):
        return self.run_main("on", "--for", "72h", "--budget", "5", "--approve-plans", *extra, **kw)

    def grant(self):
        return json.loads(self.grant_file.read_text())


class AwayGrantTest(AwayBase):
    def test_on_refuses_missing_or_invalid_limits(self):
        good = ["--for", "1h", "--budget", "1", "--approve-plans"]
        cases = [["on", "--budget", "1", "--approve-plans"], ["on", "--for", "1h", "--approve-plans"],
                 ["on", "--for", "1h", "--budget", "1"]]
        for bad in ("0h", "-1h", "abc", "73h", "4d"):
            cases.append(["on", "--for", bad, "--budget", "1", "--approve-plans"])
        for bad in ("0", "-5", "abc", "nan", "inf"):
            cases.append(["on", "--for", "1h", "--budget", bad, "--approve-plans"])
        for argv in cases:
            with self.subTest(argv=argv):
                code, _, _, inp = self.run_main(*argv)
                self.assertNotEqual(code, 0)
                self.assertFalse(self.grant_file.exists())
                inp.assert_not_called()
        # control: the same limits, valid, start a grant
        code, _, err, _ = self.run_main("on", *good)
        self.assertEqual(code, 0, err)
        self.assertTrue(self.grant_file.exists())

    def test_on_off_and_second_on(self):
        code, _, err, _ = self.on("--leader", "s1")
        self.assertEqual(code, 0, err)
        g = self.grant()
        for f in FIELDS:
            self.assertIn(f, g)
        self.assertEqual(parse(g["expires"]) - parse(g["created"]), dt.timedelta(hours=72))
        self.assertEqual(g["leader"], "s1")
        self.assertEqual(g["scopes"], ["approve-plans"])
        self.assertEqual(g["budget_usd"], 5)
        self.assertEqual(g["workspace"], os.path.realpath(self.ws))
        self.assertTrue(g["rules_added"])  # the rules `on` added, listed in the grant
        self.assertEqual(g["rules_added"], flowy_away.rules_for(g))
        self.assertEqual(g["approvals"], [])
        before = self.grant_file.read_bytes()
        code, _, err, _ = self.on()
        self.assertNotEqual(code, 0)
        self.assertIn("off", err)
        self.assertEqual(self.grant_file.read_bytes(), before)
        self.assertEqual(self.run_main("off")[0], 0)
        self.assertFalse(self.grant_file.exists())
        self.assertEqual(self.run_main("off")[0], 0)
        # an unreadable grant file: `on` keeps it, `off` removes it and warns
        self.grant_file.write_text("{not json")
        code, _, _, _ = self.on()
        self.assertNotEqual(code, 0)
        self.assertEqual(self.grant_file.read_text(), "{not json")
        code, out, err, _ = self.run_main("off")
        self.assertEqual(code, 0)
        self.assertFalse(self.grant_file.exists())
        self.assertIn("settings.json", out + err)

    def test_status_and_merge_note(self):
        code, out, _, _ = self.run_main("status")
        self.assertEqual(code, 0)
        self.assertIn("off", out)
        code, out, err, _ = self.run_main("on", "--for", "2h", "--budget", "5", "--merge")
        self.assertEqual(code, 0, err)
        self.assertIn("flowy lead", out)
        snapshot(self.ws, "a/cost/s1.json", 1.5)
        code, out, _, _ = self.run_main("status")
        self.assertEqual(code, 0)
        self.assertIn("merge", out)
        self.assertIn("flowy lead", out)
        self.assertIn("1.5", out)
        self.assertIn("3.5", out)
        self.assertIn(self.grant()["expires"][:16], out)

    def test_merge_scope_note(self):
        code, out, err, _ = self.run_main("on", "--for", "2h", "--budget", "5", "--merge")
        self.assertEqual(code, 0, err)
        self.assertIn("flowy lead merges into git.base", out)
        self.assertNotIn("nothing uses the merge grant yet", out)

    def test_check_scope_time_and_workspace(self):
        self.assertEqual(self.on()[0], 0)
        g = self.grant()
        exp = parse(g["expires"])
        now = exp - dt.timedelta(hours=1)
        ok, why = flowy_away.check("approve-plans", now=now)
        self.assertTrue(ok, why)
        link = self.other / "link"
        link.symlink_to(self.ws)
        for ws in (str(self.ws), str(link)):
            self.assertTrue(flowy_away.check("approve-plans", workspace_dir=ws, now=now)[0], ws)
        table = [("merge", None, now), ("approve-plans", None, exp), ("approve-plans", None, exp + dt.timedelta(seconds=1)),
                 ("approve-plans", str(self.other), now)]
        for scope, ws, at in table:
            with self.subTest(scope=scope, ws=ws, at=at):
                ok, why = flowy_away.check(scope, workspace_dir=ws, now=at)
                self.assertFalse(ok)
                self.assertTrue(why)
        self.assertEqual(self.run_main("check", "approve-plans")[0], 0)
        self.assertNotEqual(self.run_main("check", "merge")[0], 0)
        self.run_main("off")
        ok, why = flowy_away.check("approve-plans", now=now)
        self.assertFalse(ok)
        self.assertTrue(why)
        self.assertNotEqual(self.run_main("check", "approve-plans")[0], 0)

    def test_malformed_grant_fails_closed(self):
        code, _, err, _ = self.run_main("on", "--for", "1h", "--budget", "2", "--approve-plans")
        self.assertEqual(code, 0, err)
        good = self.grant()
        for key, bad in (("scopes", "no-approve-plans"), ("cost_baseline", float("nan")),
                         ("budget_usd", float("inf")), ("budget_usd", "5")):
            self.grant_file.write_text(json.dumps({**good, key: bad}))
            self.assertFalse(flowy_away.check("approve-plans")[0], (key, bad))
            self.assertIn("unreadable", self.run_main("status")[1])
        self.assertEqual(self.run_main("off")[0], 0)
        self.assertFalse(self.grant_file.exists())

    def test_cost_read_waits_for_recorder_lock(self):
        import fcntl
        snapshot(self.ws, "a/cost/s1.json", 1.0)
        fd = os.open(self.ws / "features" / "a" / "cost", os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            with mock.patch("time.sleep"), self.assertRaises(flowy_away.CostReadError):
                flowy_away.recorded_cost(self.ws)
        finally:
            os.close(fd)
        self.assertEqual(flowy_away.recorded_cost(self.ws), 1.0)

    def test_leader_cost_counts_against_the_budget(self):
        snapshot(self.ws, "a/cost/s1.json", 3.0)
        p = self.ws / "leader" / "r1" / "cost"
        p.mkdir(parents=True)
        (p / "x.json").write_text(json.dumps({"step": "lead-ask", "session_id": "x", "models": {"m": {"usd": 2.0}}}))
        self.assertEqual(flowy_away.recorded_cost(self.ws), 5.0)
        self.grant_file.parent.mkdir(parents=True, exist_ok=True)
        now = dt.datetime.now(dt.timezone.utc)
        g = {"id": "g1", "created": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "expires": (now + dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"), "workspace": str(self.ws),
             "scopes": ["merge"], "budget_usd": 4.0, "cost_baseline": 0.0, "leader": None, "rules_added": [],
             "approvals": []}
        self.grant_file.write_text(json.dumps(g))
        ok, why = flowy_away.check("merge", self.ws)
        self.assertFalse(ok)
        self.assertIn("budget", why)

    def test_on_refuses_a_grant_that_is_already_expired(self):
        code, _, err, _ = self.run_main("on", "--for", "0.01m", "--budget", "2", "--approve-plans")
        self.assertNotEqual(code, 0)
        self.assertFalse(self.grant_file.exists())

    def test_budget_counts_cost_since_on(self):
        snapshot(self.ws, "a/cost/s1.json", 1.0)
        snapshot(self.ws, "a/tasks/1/cost/s2.json", 0.5)
        snapshot(self.ws, "a/cost/bad.json", 0, text="{broken")
        code, _, err, _ = self.run_main("on", "--for", "1h", "--budget", "2", "--approve-plans")
        self.assertEqual(code, 0, err)
        g = self.grant()
        self.assertEqual(g["cost_baseline"], 1.5)
        self.assertEqual(flowy_away.budget_spent(g), 0)
        self.assertTrue(flowy_away.check("approve-plans")[0])
        snapshot(self.ws, "a/cost/s3.json", 0.4)
        self.assertEqual(flowy_away.budget_spent(g), 0.4)
        snapshot(self.ws, "a/tasks/1/cost/s4.json", 1.5)
        self.assertEqual(flowy_away.budget_spent(g), 1.9)
        self.assertTrue(flowy_away.check("approve-plans")[0])
        snapshot(self.ws, "a/cost/s5.json", 0.1)
        self.assertEqual(flowy_away.budget_spent(g), 2.0)
        ok, why = flowy_away.check("approve-plans")
        self.assertFalse(ok)
        self.assertTrue(why)
        snapshot(self.ws, "a/cost/s6.json", 3)
        self.assertFalse(flowy_away.check("approve-plans")[0])

    def test_sweep_removes_only_an_expired_grant(self):
        self.assertEqual(self.on()[0], 0)
        g = self.grant()
        exp = parse(g["expires"])
        with mock.patch.object(flowy_away, "remove_rules", autospec=True) as rm:
            flowy_away.sweep(now=exp - dt.timedelta(minutes=1))
            self.assertTrue(self.grant_file.exists())
            rm.assert_not_called()
            flowy_away.sweep(now=exp + dt.timedelta(seconds=1))
            rm.assert_called_once_with(g)
            self.assertFalse(self.grant_file.exists())

    def test_update_grant_never_revives_a_removed_grant(self):
        self.assertEqual(self.on()[0], 0)

        def add(g):
            g = dict(g)
            g["approvals"] = [{"feature": "f"}]
            return g

        fn = mock.Mock(side_effect=add)
        got = flowy_away.update_grant(fn)
        self.assertEqual(got["approvals"], [{"feature": "f"}])
        self.assertEqual(self.grant()["approvals"], [{"feature": "f"}])
        # expired: nothing is called or written
        g = self.grant()
        g["expires"] = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)).isoformat()
        self.grant_file.write_text(json.dumps(g))
        before = self.grant_file.read_bytes()
        fn2 = mock.Mock()
        self.assertIsNone(flowy_away.update_grant(fn2))
        fn2.assert_not_called()
        self.assertEqual(self.grant_file.read_bytes(), before)
        # gone: nothing is written
        self.grant_file.unlink()
        self.assertIsNone(flowy_away.update_grant(fn2))
        fn2.assert_not_called()
        self.assertFalse(self.grant_file.exists())

    def test_on_needs_developer_terminal_and_yes(self):
        cases = [("no terminal", {}, False, "yes")]
        for var in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_SANDBOX", "CODEX_THREAD_ID", "FLOWY_TASK_DIR"):
            cases.append((var, {var: "1"}, True, "yes"))
        for typed in ("y", "YES", "", EOFError()):
            cases.append((f"typed {typed!r}", {}, True, typed))
        for label, env, tty, typed in cases:
            with self.subTest(case=label), mock.patch.dict(os.environ, env):
                code, _, _, _ = self.on(tty=tty, answer=typed)
                self.assertNotEqual(code, 0)
                self.assertFalse(self.grant_file.exists())
        # control: a terminal and `yes` start the grant
        code, _, err, inp = self.on(tty=True, answer="yes")
        self.assertEqual(code, 0, err)
        inp.assert_called_once()
        self.assertTrue(self.grant_file.exists())


def iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class AwayStatusApprovalsTest(AwayBase):
    def test_status_lists_approvals_and_changed_plan(self):
        self.assertEqual(self.on()[0], 0)
        entries = []
        for name, who, ts in (("alpha", "claude-opus-5-5", "2026-12-30T01:02:03Z"), ("beta", "leader", "2026-12-30T04:05:06Z")):
            fdir = self.ws / "features" / name
            fdir.mkdir()
            (fdir / "1_plan.md").write_text("plan v1\n")
            entries.append({"feature": name, "approver": who, "ts": ts, "plan_sha": flowy_approval.plan_sha(fdir)})
        g = self.grant()
        g["approvals"] = entries
        self.grant_file.write_text(json.dumps(g))
        (self.ws / "features" / "beta" / "1_plan.md").write_text("plan v2\n")
        code, out, err, _ = self.run_main("status")
        self.assertEqual(code, 0, err)
        lines = {n: [l for l in out.splitlines() if n in l] for n in ("alpha", "beta")}
        self.assertEqual([len(v) for v in lines.values()], [1, 1], out)
        for name, who, ts in (("alpha", "claude-opus-5-5", "2026-12-30T01:02:03Z"), ("beta", "leader", "2026-12-30T04:05:06Z")):
            self.assertIn(who, lines[name][0])
            self.assertIn(ts, lines[name][0])
        self.assertNotIn("plan changed since approval", lines["alpha"][0])
        self.assertIn("plan changed since approval", lines["beta"][0])
        self.assertEqual(out.count("plan changed since approval"), 1)


class StatusDecisionsTest(AwayBase):
    """`status` lists the plan decisions of the grant's workspace since the grant started (task 2 of #878; ADR 0074)."""

    def put(self, feature, *records, raw=()):
        fdir = self.ws / "features" / feature
        fdir.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(r) for r in records] + list(raw)
        (fdir / "answers.jsonl").write_text("".join(x + "\n" for x in lines))

    def rec(self, by, ts, answer="approved", route="leader", rules=(), cost=None):
        return {"kind": "plan-approval", "question": "approve 1_plan.md", "fingerprint": "abc", "answer": answer, "by": by,
                "confidence": None, "scope": "feature", "ts": ts, "held": None, "route": route, "rules": list(rules),
                "cost_usd": cost}

    def test_status_lists_decisions(self):
        self.assertEqual(self.on()[0], 0)
        started = parse(self.grant()["created"])
        iso = lambda delta: (started + dt.timedelta(seconds=delta)).strftime("%Y-%m-%dT%H:%M:%SZ")
        code, out, err, _ = self.run_main("status")
        self.assertEqual(code, 0, err)
        self.assertIn("decisions: none", out)
        self.put("alpha", self.rec("before-man", iso(-3600)),
                 self.rec("opus-late", iso(60), route="plan_approver", rules=["risk"], cost=0.5))
        self.put("beta", self.rec("rejector", iso(120), answer="rejected", route="plan_approver", rules=["tasks"]),
                 raw=["{not json"])
        code, out, err, _ = self.run_main("status")
        self.assertEqual(code, 0, err)
        decisions = [l for l in out.splitlines() if l.startswith("decision:")]
        self.assertEqual(len(decisions), 2, out)
        self.assertNotIn("before-man", out)
        self.assertNotIn("decisions: none", out)
        late = next(l for l in decisions if "opus-late" in l)
        for part in ("alpha", "approved", "by opus-late", "route plan_approver", "risk", "cost 0.5"):
            self.assertIn(part, late)
        rej = next(l for l in decisions if "rejector" in l)
        for part in ("beta", "rejected", "route plan_approver", "tasks", "cost -"):
            self.assertIn(part, rej)
        self.assertIn("decisions: 1 malformed line(s) skipped", out)
        self.assertLess(out.index("opus-late"), out.index("decisions: 1 malformed"))
        self.put("alpha", self.rec("before-man", iso(-3600)))
        self.put("beta", self.rec("before-man", iso(-60)))
        code, out, err, _ = self.run_main("status")
        self.assertIn("decisions: none", out)
        self.assertNotIn("decision:", out)


class RulesTest(AwayBase):
    """Permission rules in ~/.claude/settings.json: added by `on`, removed by `off` and by the sweep (task 3 of 872)."""

    def setUp(self):
        super().setUp()
        self.flowy = self.home / "git" / "flowy"
        p = mock.patch.object(flowy_away, "flowy_home", return_value=self.flowy)
        p.start()
        self.addCleanup(p.stop)
        self.settings = self.home / ".claude" / "settings.json"
        self.rules = [f"Bash({form}/bin/flowy away {cmd}:*)" for form in ("~/git/flowy", f"{self.flowy}")
                      for cmd in ("approve", "reject", "review")]

    def write_settings(self, data):
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.settings.write_text(json.dumps(data, indent=2) + "\n")

    def read_settings(self):
        return json.loads(self.settings.read_text())

    def allow(self):
        return self.read_settings().get("permissions", {}).get("allow", [])

    def expired_grant(self, rules):
        now = dt.datetime.now(dt.timezone.utc)
        g = {"id": "old", "created": iso(now - dt.timedelta(hours=2)), "expires": iso(now - dt.timedelta(hours=1)),
             "workspace": os.path.realpath(self.ws), "scopes": ["approve-plans"], "budget_usd": 5, "cost_baseline": 0,
             "leader": None, "rules_added": list(rules), "approvals": []}
        flowy_away.save_grant(g)
        return g

    def failing_settings_replace(self, seen=None):
        real = os.replace

        def replace(src, dst, *a, **kw):
            if os.path.realpath(dst) == os.path.realpath(self.settings):
                if seen is not None and self.grant_file.exists():
                    seen.append(self.grant()["rules_added"])
                raise OSError("disk full")
            return real(src, dst, *a, **kw)

        return mock.patch("os.replace", side_effect=replace)

    def test_on_prints_rules_before_confirm(self):
        self.write_settings({"permissions": {"allow": ["Bash(ls:*)"]}})
        before = self.settings.read_bytes()
        seen = []

        def prompt(*a):
            seen.append(self.out.getvalue())
            return "no"

        code, _, _, inp = self.on(answer=prompt)
        self.assertNotEqual(code, 0)
        inp.assert_called_once()
        self.assertEqual(len(seen), 1)
        self.assertEqual(len(self.rules), 6)
        for r in self.rules:
            self.assertIn(r, seen[0])
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertFalse(self.grant_file.exists())

    def test_off_removes_only_added_rules(self):
        original = {"model": "opus", "env": {"A": "1"}, "hooks": {"Stop": []},
                    "permissions": {"allow": ["Bash(ls:*)", self.rules[0], "Read(~/x)"], "deny": ["Bash(rm:*)"],
                                    "additionalDirectories": ["/d"]}}
        self.write_settings(original)
        code, _, err, _ = self.on()
        self.assertEqual(code, 0, err)
        allow = self.allow()
        for r in self.rules:
            self.assertEqual(allow.count(r), 1, r)
        self.assertEqual(self.grant()["rules_added"], self.rules[1:])  # not the one that was already there
        self.assertEqual(self.read_settings()["model"], "opus")
        self.assertEqual(self.run_main("off")[0], 0)
        self.assertEqual(self.read_settings(), original)
        self.assertFalse(self.grant_file.exists())
        # `--merge` alone adds no rule and leaves the file as it is
        before = self.settings.read_bytes()
        code, _, err, _ = self.run_main("on", "--for", "1h", "--budget", "5", "--merge")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.grant()["rules_added"], [])
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertEqual(self.run_main("off")[0], 0)
        self.assertEqual(self.settings.read_bytes(), before)

    def test_failed_settings_write_keeps_user_rules(self):
        self.write_settings({"permissions": {"allow": ["Bash(ls:*)"]}})
        before = self.settings.read_bytes()
        seen = []
        with self.failing_settings_replace(seen):
            code, _, _, _ = self.on()
        self.assertNotEqual(code, 0)
        self.assertEqual(seen, [self.rules])  # the grant listed every rule before the write was tried
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertEqual(self.allow(), ["Bash(ls:*)"])
        self.assertIsNone(flowy_away.active_grant())
        self.assertFalse(flowy_away.check("approve-plans")[0])
        self.assertEqual(list(self.settings.parent.glob("*tmp*")) + list(self.settings.parent.glob(".settings*")), [])

    def test_status_sweeps_expired_grant(self):
        self.write_settings({"permissions": {"allow": ["Bash(ls:*)", *self.rules[:2]]}})
        self.expired_grant(self.rules[:2])
        code, out, _, _ = self.run_main("status")
        self.assertEqual(code, 0)
        self.assertEqual(self.allow(), ["Bash(ls:*)"])
        self.assertFalse(self.grant_file.exists())
        self.assertIn("off", out)

    def test_on_sweeps_expired_grant_first(self):
        self.write_settings({"permissions": {"allow": ["Bash(ls:*)", *self.rules]}})
        self.expired_grant(self.rules)
        code, _, err, _ = self.on()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.grant()["rules_added"], self.rules)
        self.assertEqual(self.allow(), ["Bash(ls:*)", *self.rules])
        self.assertEqual(self.run_main("off")[0], 0)
        self.assertEqual(self.allow(), ["Bash(ls:*)"])
        self.assertFalse(self.grant_file.exists())

    def test_off_write_failure_expires_grant(self):
        self.write_settings({"permissions": {"allow": ["Bash(ls:*)"]}})
        self.assertEqual(self.on()[0], 0)
        added = self.grant()["rules_added"]
        self.assertEqual(added, self.rules)
        with self.failing_settings_replace():
            code, _, err, _ = self.run_main("off")
        self.assertNotEqual(code, 0)
        self.assertTrue(err.strip())
        self.assertTrue(self.grant_file.exists())
        g = self.grant()
        self.assertEqual(g["rules_added"], added)
        self.assertLessEqual(parse(g["expires"]), dt.datetime.now(dt.timezone.utc))
        self.assertFalse(flowy_away.check("approve-plans")[0])
        for r in self.rules:
            self.assertIn(r, self.allow())
        flowy_away.sweep()
        self.assertEqual(self.allow(), ["Bash(ls:*)"])
        self.assertFalse(self.grant_file.exists())

    def test_on_never_leaves_an_active_grant_when_settings_fail(self):
        self.write_settings({"permissions": {"allow": ["Bash(ls:*)"]}})
        real = flowy_away.save_grant
        states = []

        def save(g):
            states.append(parse(g["expires"]) <= dt.datetime.now(dt.timezone.utc))
            return real(g)

        with mock.patch.object(flowy_away, "save_grant", side_effect=save), self.failing_settings_replace():
            code, _, _, _ = self.on()
        self.assertNotEqual(code, 0)
        self.assertTrue(states and all(states), "the grant was active before the settings were written")
        self.assertFalse(flowy_away.check("approve-plans")[0])

    def test_off_revokes_without_settings_dir_when_no_rules(self):
        self.assertEqual(self.run_main("on", "--for", "1h", "--budget", "5", "--merge")[0], 0)
        self.assertEqual(self.run_main("off")[0], 0)
        self.assertFalse(self.grant_file.exists())

    def test_off_revokes_before_settings_lock(self):
        self.assertEqual(self.on()[0], 0)
        with mock.patch.object(flowy_away.flowy_config, "settings_lock", side_effect=OSError("read-only")):
            code, _, err, _ = self.run_main("off")
        self.assertNotEqual(code, 0)
        self.assertIn("revoked", err)
        self.assertFalse(flowy_away.check("approve-plans")[0])

    def test_failed_write_does_not_claim_a_concurrent_writers_rule(self):
        self.write_settings({"permissions": {"allow": []}})
        theirs = self.rules[0]
        n = []
        real = flowy_away.save_grant

        def other_writer(g):
            real(g)
            n.append(1)
            if len(n) >= 2:  # after each proposal another writer changes the file; the last adds the same rule
                data = self.read_settings()
                data.setdefault("x", []).append(len(n))
                if len(n) == 6:
                    data["permissions"]["allow"].append(theirs)
                self.write_settings(data)

        with mock.patch.object(flowy_away, "save_grant", side_effect=other_writer):
            code, _, _, _ = self.on()
        self.assertNotEqual(code, 0)
        self.assertIn(theirs, self.allow())

    def test_unreadable_settings_target_keeps_expired_grant(self):
        target = self.home / "elsewhere" / "s.json"
        target.parent.mkdir()
        target.write_text(json.dumps({"permissions": {"allow": list(self.rules)}}))
        self.settings.parent.mkdir(parents=True)
        self.settings.symlink_to(target)
        self.expired_grant(self.rules)
        target.parent.chmod(0)
        try:
            with self.assertRaises(OSError):
                flowy_away.sweep()
        finally:
            target.parent.chmod(0o700)
        self.assertTrue(self.grant_file.exists())
        flowy_away.sweep()
        self.assertFalse(self.grant_file.exists())
        self.assertTrue(self.settings.is_symlink())
        self.assertEqual(json.loads(target.read_text())["permissions"]["allow"], [])

    def test_settings_changed_before_replace_retries(self):
        self.write_settings({"permissions": {"allow": ["Bash(ls:*)"]}})
        real_save = flowy_away.save_grant
        injected = []

        def save(g):
            if g.get("rules_added") and not injected:  # after the first read of the settings, before the replace
                injected.append(1)
                st = self.read_settings()
                st["other"] = "kept"
                st["permissions"]["allow"].append(self.rules[0])
                self.write_settings(st)
            return real_save(g)

        with mock.patch.object(flowy_away, "save_grant", side_effect=save):
            code, _, err, _ = self.on()
        self.assertEqual(code, 0, err)
        self.assertTrue(injected)
        st = self.read_settings()
        self.assertEqual(st["other"], "kept")
        for r in self.rules:
            self.assertEqual(st["permissions"]["allow"].count(r), 1, r)
        self.assertEqual(self.grant()["rules_added"], self.rules[1:])
        self.assertEqual(self.run_main("off")[0], 0)
        self.assertEqual(self.read_settings(), {"other": "kept", "permissions": {"allow": ["Bash(ls:*)", self.rules[0]]}})


class AwayCliTest(unittest.TestCase):
    def test_on_without_terminal_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"HOME": tmp, "PATH": os.environ["PATH"]}
            r = subprocess.run([str(BIN / "flowy"), "away", "on", "--for", "1h", "--budget", "1", "--approve-plans"],
                               cwd=tmp, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("terminal", r.stderr)
            self.assertFalse((pathlib.Path(tmp) / ".config" / "flowy" / "away.json").exists())


if __name__ == "__main__":
    unittest.main()
