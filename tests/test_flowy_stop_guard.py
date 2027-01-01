import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.helpers import BIN
from tests.state_helper import write_state

SCRIPT = BIN / "flowy-stop-guard.py"


_HOME = []


def _default_home():
    """An empty temp HOME for every hook run that names none: the hook sweeps the developer's away grant."""
    if not _HOME:
        _HOME.append(tempfile.TemporaryDirectory())
    return _HOME[0].name


def run(payload, env=None, raw=None, cwd=None):
    stdin = raw if raw is not None else json.dumps(payload)
    e = {k: v for k, v in os.environ.items() if k not in ("AGTERM_SESSION_ID", "FLOWY_STOP_PS")}
    e["HOME"] = _default_home()
    e.update(env or {})
    return subprocess.run(["python3", "-I", str(SCRIPT)], input=stdin, capture_output=True, text=True,
                          env=e, cwd=cwd, timeout=10)

RULE = "Bash(~/git/flowy/bin/flowy away approve:*)"


def expired_grant_home(root):
    """A temp HOME with an expired away grant and its rule (plus a user rule) in the Claude settings."""
    home = Path(root) / "home"
    (home / ".config" / "flowy").mkdir(parents=True)
    (home / ".claude").mkdir()
    g = {"id": "old", "created": "2020-01-01T00:00:00Z", "expires": "2020-01-02T00:00:00Z", "workspace": "/w",
         "scopes": ["approve-plans"], "budget_usd": 5, "cost_baseline": 0, "leader": None, "rules_added": [RULE],
         "approvals": []}
    (home / ".config" / "flowy" / "away.json").write_text(json.dumps(g))
    (home / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"allow": ["Bash(ls:*)", RULE]}}))
    return home


class StopGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.feature = self.dir / "f"
        self.feature.mkdir()

    def state(self, needs):
        write_state(self.feature, {"needs": needs}, home=_default_home())  # the hook runs under it

    def transcript(self, bind=True):
        lines = [{"type": "user", "message": {"content": "hi"}}]
        if bind:
            lines.append({"type": "user", "message": {"content": [{
                "type": "tool_result", "tool_use_id": "t1",
                "content": f"FLOWY-BIND={self.feature} step=orchestrator"}]}})
        p = self.dir / "t.jsonl"
        p.write_text("\n".join(json.dumps(l) for l in lines) + "\n")
        return p

    def payload(self, active=False, bind=True):
        return {"transcript_path": str(self.transcript(bind)), "stop_hook_active": active, "cwd": str(self.dir)}

    def assertAllowed(self, r):
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")

    def test_expired_grant_swept_first(self):
        home = expired_grant_home(self.dir)
        r = run(self.payload(active=True), env={"HOME": str(home), "FLOWY_STOP_PS": ""})
        self.assertAllowed(r)
        self.assertFalse((home / ".config" / "flowy" / "away.json").exists())
        allow = json.loads((home / ".claude" / "settings.json").read_text())["permissions"]["allow"]
        self.assertEqual(allow, ["Bash(ls:*)"])

    POLLED = [{"id": "approve-plan", "poll": True, "reply": "board"}]

    def test_blocks_with_open_polled_need(self):
        self.state(self.POLLED)
        r = run(self.payload(), env={"FLOWY_STOP_PS": ""})
        self.assertEqual(r.returncode, 0)
        out = json.loads(r.stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("wait --any --timeout 0", out["reason"])
        self.assertNotIn("--timeout 3600", out["reason"])
        self.assertIn(str(self.feature), out["reason"])
        self.assertIn("approve-plan", out["reason"])
        with self.subTest("plan-only asker"):  # `wait --any` leaves its need out
            self.state([{"id": "approve-plan", "poll": True, "reply": "board", "to": "bbb:1"}])
            run_dir = self.feature / ".run"
            run_dir.mkdir()
            (run_dir / "plan-r1.session").write_text("BBB\n")
            r = run(self.payload(), env={"FLOWY_STOP_PS": "", "AGTERM_SESSION_ID": "BBB"})
            reason = json.loads(r.stdout)["reason"]
            self.assertIn("wait approve-plan --timeout 0", reason)
            self.assertNotIn("--any", reason)
            self.assertNotIn("--timeout 3600", reason)

    def test_stop_hook_active_allows(self):
        self.state(self.POLLED)
        self.assertAllowed(run(self.payload(active=True), env={"FLOWY_STOP_PS": ""}))

    def test_allowed_cases(self):
        env = {"FLOWY_STOP_PS": ""}
        with self.subTest("no needs"):
            self.state([])
            self.assertAllowed(run(self.payload(), env=env))
        with self.subTest("non-polled need only"):
            self.state([{"id": "x", "reply": "board"}, {"id": "y", "poll": False}, "junk"])
            self.assertAllowed(run(self.payload(), env=env))
        with self.subTest("no bind line"):
            self.state(self.POLLED)
            self.assertAllowed(run(self.payload(bind=False), env=env))
        with self.subTest("no state.json"):
            (self.feature / "state.json").unlink()
            self.assertAllowed(run(self.payload(), env=env))
        with self.subTest("malformed stdin"):
            self.assertAllowed(run(None, env=env, raw="not json"))

    def test_other_session_need_ignored(self):
        self.state([{"id": "approve-plan", "poll": True, "to": "AAA:1"}])
        self.assertAllowed(run(self.payload(), env={"FLOWY_STOP_PS": "", "AGTERM_SESSION_ID": "BBB"}))

    def test_own_session_need_blocks(self):
        self.state([{"id": "approve-plan", "poll": True, "to": "bbb:1"}])
        r = run(self.payload(), env={"FLOWY_STOP_PS": "", "AGTERM_SESSION_ID": "BBB"})
        self.assertEqual(json.loads(r.stdout)["decision"], "block")

    def test_running_waiter_allows(self):
        self.state(self.POLLED)
        ps = f"/bin/zsh\npython3 /x/bin/flowy-state {self.feature} wait --any --timeout 3600\n"
        self.assertAllowed(run(self.payload(), env={"FLOWY_STOP_PS": ps}))

    def test_waiter_for_other_folder_does_not_allow(self):
        self.state(self.POLLED)
        ps = "python3 /x/bin/flowy-state /elsewhere/g wait --any\n"
        r = run(self.payload(), env={"FLOWY_STOP_PS": ps})
        self.assertEqual(json.loads(r.stdout)["decision"], "block")

    def test_error_is_silent(self):
        self.state(self.POLLED)
        env = {"FLOWY_STOP_PS": ""}
        for r in (run(None, env=env, raw="garbage"),
                  run({"transcript_path": str(self.dir / "missing.jsonl")}, env=env),
                  run({"transcript_path": str(self.dir)}, env=env),
                  run({}, env=env)):
            self.assertAllowed(r)
            self.assertLessEqual(len(r.stderr.strip().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
