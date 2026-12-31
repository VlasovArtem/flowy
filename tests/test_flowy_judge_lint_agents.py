"""flowy-judge and flowy-spec-lint on codex / agy, the FLOWY_AGENT override and the fallback (AC-12, AC-13)."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

from tests.helpers import BIN, fake_calls, fake_cli, run_env

SPEC = "# Specs\n## Acceptance criteria\n- **AC-1** a\n- **AC-2** b\n## Scope\n- In: x\n"
FINDING = [{"kind": "vague", "ref": "AC-1", "text": "no observable result", "fix": "name the status"}]


class JudgeLintAgentsBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name).resolve()
        self.home = self.tmp / "home"
        (self.home / ".config" / "flowy").mkdir(parents=True)
        (self.home / ".config" / "flowy" / "accounts.json").write_text(
            json.dumps({"claude": ["default"], "codex": ["default"], "agy": ["default"]}))
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.codex = fake_cli(self.tmp / "bin" / "codex")
        self.agy = fake_cli(self.tmp / "bin" / "agy")
        self.claude = fake_cli(self.tmp / "bin" / "claude")

    def env(self, **extra):
        e = {k: v for k, v in os.environ.items()
             if k not in ("FLOWY_WS", "FLOWY_AGENT", "FLOWY_ORCHESTRATOR_AGENT", "XDG_CONFIG_HOME")}
        e.update(HOME=str(self.home), FLOWY_CODEX_BIN=str(self.codex), FLOWY_AGY_BIN=str(self.agy),
                 FLOWY_CLAUDE_BIN=str(self.claude))
        e.update(extra)
        return e

    def set_answer(self, cli, answer, code=0):
        pathlib.Path(str(cli) + ".answer").write_text(answer)
        pathlib.Path(str(cli) + ".code").write_text(str(code))


class FlowyJudgeAgentsTest(JudgeLintAgentsBase):
    def configure(self, **judge):
        (self.home / ".config" / "flowy" / "agents.json").write_text(json.dumps({"judge": judge}))

    def judge(self, *args, **env):
        return run_env("flowy-judge", "is it ok?", "--text", "some state", *args, cwd=self.work, env=self.env(**env))

    def test_judge_codex_runner(self):
        self.configure(provider="codex", model="m-codex")
        self.set_answer(self.codex, "0.9\n")
        code, out, err = self.judge()
        self.assertEqual((code, out), (0, ["yes 0.9"]), err)
        (call,) = fake_calls(self.codex)
        self.assertEqual(call["argv"], ["-s", "danger-full-access", "-a", "never", "exec", "-m", "m-codex", "-"])
        self.assertIn("some state", call["stdin"])
        self.assertIn("is it ok?", call["stdin"])
        self.assertEqual(fake_calls(self.claude), [])
        # the same answer through claude prints the same line
        self.configure(provider="claude", model="m-claude")
        self.set_answer(self.claude, "0.9\n")
        self.assertEqual(self.judge()[:2], (0, ["yes 0.9"]))

    def test_suite_ignores_inherited_task_dir(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        inherited = self.tmp / "inherited"
        inherited.mkdir()
        env = {**os.environ, "FLOWY_TASK_DIR": str(inherited), "FLOWY_STEP": "check", "FLOWY_SPAWN": "s1"}
        a = subprocess.run(
            [sys.executable, "-m", "unittest", "tests.test_flowy_judge_lint_agents.FlowyJudgeAgentsTest.test_judge_codex_runner"],
            cwd=root, env=env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertEqual(list(inherited.iterdir()), [])
        code = "import os, tests; print([v for v in ('FLOWY_TASK_DIR', 'FLOWY_STEP', 'FLOWY_SPAWN') if v in os.environ])"
        b = subprocess.run([sys.executable, "-c", code], cwd=root, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(b.returncode, 0, b.stderr)
        self.assertEqual(b.stdout.strip(), "[]")
        # a test can still set the variable on purpose
        task = self.tmp / "task"
        task.mkdir()
        self.configure(provider="codex", model="m-codex")
        self.set_answer(self.codex, "0.9\n")
        self.assertEqual(self.judge(FLOWY_TASK_DIR=str(task))[:2], (0, ["yes 0.9"]))
        lines = (task / "judge.log").read_text().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["verdict"], "yes")

    def test_judge_codex_choice_and_no(self):
        self.configure(provider="codex", model="m-codex")
        self.set_answer(self.codex, "b 0.8\n")
        code, out, err = run_env("flowy-judge", "which?", "--text", "s", "--choice", "a,b", cwd=self.work, env=self.env())
        self.assertEqual((code, out), (0, ["b 0.8"]), err)
        self.set_answer(self.codex, "0.1\n")
        self.assertEqual(self.judge()[:2], (1, ["no 0.1"]))

    def test_judge_agy_runner(self):
        self.configure(provider="agy", model="m-agy")
        self.set_answer(self.agy, "0.85\n")
        code, out, err = self.judge()
        self.assertEqual((code, out), (0, ["yes 0.85"]), err)
        (call,) = fake_calls(self.agy)
        self.assertIn("-p", call["argv"])
        self.assertEqual(call["argv"][call["argv"].index("--model") + 1], "m-agy")
        for flag in ("--sandbox", "--disable-slash-commands"):
            self.assertIn(flag, call["argv"])
        self.assertEqual(call["argv"][call["argv"].index("--mode") + 1], "plan")
        self.assertTrue(any("some state" in a and "is it ok?" in a for a in call["argv"]), call["argv"])

    def test_judge_unparsable_codex_answer_is_unsure(self):
        self.configure(provider="codex", model="m-codex")
        self.set_answer(self.codex, "no idea\n")
        code, out, _ = self.judge()
        self.assertEqual(code, 2)
        self.assertTrue(out[0].startswith("unsure"), out)

    def test_override_reaches_judge(self):
        self.configure(provider="claude", model="m-claude", fallback_model="m-fb")
        self.set_answer(self.codex, "0.9\n")
        code, out, err = self.judge(FLOWY_AGENT="codex")
        self.assertEqual((code, out), (0, ["yes 0.9"]), err)
        self.assertEqual(len(fake_calls(self.codex)), 1)
        self.assertEqual(fake_calls(self.claude), [], "claude is called only when the override fails")
        self.assertNotIn("fallback judge", err)

    def test_judge_falls_back_to_configured(self):
        self.configure(provider="codex", model="m-codex", fallback="claude", fallback_model="m-fb")
        self.set_answer(self.codex, "", code=1)
        self.set_answer(self.claude, "0.9\n")
        code, out, err = self.judge()
        self.assertEqual((code, out[0].split()[:2]), (0, ["yes", "0.9"]), err)
        (call,) = fake_calls(self.claude)
        self.assertEqual(call["argv"][call["argv"].index("--model") + 1], "m-fb")
        self.assertEqual(call["argv"], ["-p", "--model", "m-fb", "--tools", "", "--strict-mcp-config"])
        self.assertIn("fallback judge: codex -> claude", err)

    def test_codex_override_does_not_send_judge_context_to_fallback(self):
        self.configure(provider="claude", model="m-claude", fallback="agy")
        self.set_answer(self.codex, "", code=1)
        code, _, err = self.judge(FLOWY_AGENT="codex")
        self.assertEqual(code, 2, err)
        self.assertEqual(len(fake_calls(self.codex)), 1)
        self.assertEqual(fake_calls(self.claude), [])
        self.assertEqual(fake_calls(self.agy), [])

    def test_conflicting_provider_reports_unsure_without_launch(self):
        self.configure(provider="claude", model="m-claude")
        code, out, err = self.judge("--json", "--provider", "claude", FLOWY_AGENT="codex")
        self.assertEqual(code, 2, err)
        self.assertEqual(json.loads(out[0])["verdict"], "unsure")
        self.assertEqual(fake_calls(self.claude), [])

    def test_both_fail_exit_codes(self):
        self.configure(provider="codex", model="m-codex", fallback="claude", fallback_model="m-fb")
        self.set_answer(self.codex, "", code=1)
        self.set_answer(self.claude, "", code=1)
        code, out, err = self.judge("--json")
        self.assertEqual(code, 2, err)
        res = json.loads(out[0])
        self.assertEqual(res["verdict"], "unsure")
        self.assertIsNone(res["provider"])
        self.assertEqual(len(res["errors"]), 2, res)
        self.assertEqual(len(fake_calls(self.codex)), 1)
        self.assertEqual(len(fake_calls(self.claude)), 1)

    def test_no_fallback_when_first_try_works(self):
        self.configure(provider="codex", model="m-codex", fallback="claude", fallback_model="m-fb")
        self.set_answer(self.codex, "0.9\n")
        code, _, err = self.judge()
        self.assertEqual(code, 0, err)
        self.assertEqual(fake_calls(self.claude), [])
        self.assertNotIn("fallback judge", err)


class FlowySpecLintAgentsTest(JudgeLintAgentsBase):
    def setUp(self):
        super().setUp()
        self.feat = self.tmp / "ws" / "features" / "f"
        self.feat.mkdir(parents=True)
        (self.feat / "0_specs.md").write_text(SPEC)

    def configure(self, **lint):
        (self.tmp / "ws" / "flowy.yaml").write_text(
            json.dumps({"agents": {"spec_lint": lint}, "agent_accounts": {"claude": ["default"], "codex": ["default"],
                                                                          "agy": ["default"]}}))

    def lint(self, *args, **env):
        return run_env("flowy-spec-lint", str(self.feat), *args, cwd=self.work, env=self.env(**env))

    def result(self):
        return json.loads((self.feat / "spec-lint.json").read_text())

    def test_spec_lint_codex_runner(self):
        self.configure(provider="codex", model="m-codex")
        self.set_answer(self.codex, "[]")
        code, out, err = self.lint()
        self.assertEqual((code, out), (0, ["PASS no findings"]), err)
        self.assertEqual(self.result()["model"], "m-codex")
        (call,) = fake_calls(self.codex)
        self.assertEqual(call["argv"], ["-s", "danger-full-access", "-a", "never", "exec", "-m", "m-codex", "-"])
        self.assertIn("**AC-1** a", call["stdin"])
        self.set_answer(self.codex, json.dumps(FINDING))
        code, out, err = self.lint()
        self.assertEqual(code, 1, err)
        self.assertEqual(out, ["vague AC-1: no observable result | fix: name the status"])
        self.assertEqual(self.result()["findings"], FINDING)

    def test_spec_lint_agy_runner(self):
        self.configure(provider="agy", model="m-agy")
        self.set_answer(self.agy, json.dumps(FINDING))
        code, out, err = self.lint()
        self.assertEqual(code, 1, err)
        (call,) = fake_calls(self.agy)
        self.assertIn("-p", call["argv"])
        self.assertEqual(call["argv"][call["argv"].index("--model") + 1], "m-agy")
        for flag in ("--sandbox", "--disable-slash-commands"):
            self.assertIn(flag, call["argv"])
        self.assertEqual(call["argv"][call["argv"].index("--mode") + 1], "plan")
        self.assertTrue(any("**AC-1** a" in a for a in call["argv"]))
        self.assertEqual(self.result()["findings"], FINDING)

    def test_override_reaches_lint(self):
        self.configure(provider="claude", model="m-claude", fallback_model="m-fb")
        self.set_answer(self.codex, "[]")
        code, out, err = self.lint(FLOWY_AGENT="codex")
        self.assertEqual((code, out), (0, ["PASS no findings"]), err)
        self.assertEqual(len(fake_calls(self.codex)), 1)
        self.assertEqual(fake_calls(self.claude), [])
        self.assertNotIn("fallback", err)

    def test_codex_override_does_not_send_spec_to_fallback(self):
        self.configure(provider="claude", model="m-claude", fallback="agy")
        self.set_answer(self.codex, "invalid json")
        code, _, err = self.lint(FLOWY_AGENT="codex")
        self.assertEqual(code, 2, err)
        self.assertEqual(len(fake_calls(self.codex)), 1)
        self.assertEqual(fake_calls(self.claude), [])
        self.assertEqual(fake_calls(self.agy), [])

    def test_spec_lint_codex_fallback_without_fallback_model(self):
        # a claude-configured lint with `fallback: codex` and no fallback_model: codex gets its own default
        # model (never None, never a Claude model), and the Claude default applies when claude is the fallback
        self.configure(provider="claude", model="m-claude", fallback="codex")
        self.set_answer(self.claude, "", code=1)
        self.set_answer(self.codex, "[]")
        code, _, err = self.lint()
        self.assertEqual(code, 0, err)
        (call,) = fake_calls(self.codex)
        self.assertNotIn("None", call["argv"])
        self.assertNotIn("m-claude", call["argv"])
        self.assertNotIn("claude-haiku-5-5", call["argv"])
        self.assertEqual(call["argv"][:6], ["-s", "danger-full-access", "-a", "never", "exec", "-m"])

    def test_spec_lint_codex_without_model_uses_codex_default(self):
        self.configure(provider="codex")
        self.set_answer(self.codex, "[]")
        code, _, err = self.lint()
        self.assertEqual(code, 0, err)
        (call,) = fake_calls(self.codex)
        self.assertNotIn("claude-haiku-5-5", call["argv"])
        self.assertNotIn("None", call["argv"])

    def test_spec_lint_configured_codex_falls_back_to_claude(self):
        self.configure(provider="codex", model="m-codex", fallback_model="m-fb")
        self.set_answer(self.codex, "", code=1)
        self.set_answer(self.claude, "[]")
        code, _, err = self.lint()
        self.assertEqual(code, 0, err)
        (call,) = fake_calls(self.claude)
        self.assertEqual(call["argv"][call["argv"].index("--model") + 1], "m-fb")
        self.assertIn("fallback spec-lint: codex -> claude", err)

    def test_conflicting_provider_reports_error_without_launch(self):
        self.configure(provider="claude", model="m-claude")
        code, _, err = self.lint("--provider", "claude", FLOWY_AGENT="codex")
        self.assertEqual(code, 2, err)
        self.assertIn("Codex selector", err)
        self.assertEqual(fake_calls(self.claude), [])

    def test_both_fail_exit_codes(self):
        self.configure(provider="codex", model="m-codex", fallback_model="m-fb")
        self.set_answer(self.codex, "", code=1)
        self.set_answer(self.claude, "", code=1)
        code, out, err = self.lint()
        self.assertEqual(code, 2)
        self.assertIn("ERROR", err)
        self.assertFalse((self.feat / "spec-lint.json").exists())

    def test_unparsable_codex_answer_falls_back_then_errors(self):
        self.configure(provider="codex", model="m-codex")
        self.set_answer(self.codex, "not json")
        self.set_answer(self.claude, "also not json")
        code, _, err = self.lint()
        self.assertEqual(code, 2)
        self.assertFalse((self.feat / "spec-lint.json").exists())

    def test_provider_none_still_skips(self):
        self.configure(provider="none")
        code, out, err = self.lint(FLOWY_AGENT="codex")
        self.assertEqual(code, 0, err)
        self.assertEqual(out, ["SKIP agents.spec_lint.provider is none"])
        self.assertEqual(fake_calls(self.codex), [])


if __name__ == "__main__":
    unittest.main()
