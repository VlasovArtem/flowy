import importlib.machinery
import importlib.util
import json
import os
import pathlib
import stat
import tempfile
import time
import unittest

from tests.helpers import run_env, write_exec

SPEC = ("# Specs\n## Acceptance criteria\n- **AC-1** a\n- **AC-2** b\n## Scope\n- In: x\n"
        "## Spec lint\n- OLD-RESOLUTION\n")
FAKE = """#!/bin/sh
printf '%s\\n' "$@" > "${0%/*}"/argv
printf '%s\\n%s\\n' "$FLOWY_TASK_DIR" "$FLOWY_STEP" > "${0%/*}"/env
cat > "${0%/*}"/stdin
cat "${0%/*}"/answer
exit $(cat "${0%/*}"/code 2>/dev/null || echo 0)
"""


def finding(kind="vague", ref="AC-1", text="t", fix="f"):
    return {"kind": kind, "ref": ref, "text": text, "fix": fix}


class FlowySpecLintTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name).resolve()
        self.feat = self.tmp / "features" / "f"
        self.feat.mkdir(parents=True)
        (self.feat / "0_specs.md").write_text(SPEC)
        self.fake = self.tmp / "fake"
        write_exec(self.fake, FAKE)
        (self.tmp / "answer").write_text("[]")

    def answer(self, text):
        (self.tmp / "answer").write_text(text if isinstance(text, str) else json.dumps(text))

    def run_lint(self, *args, env=None):
        e = {k: v for k, v in os.environ.items() if k != "FLOWY_WS"}
        e["FLOWY_CLAUDE_BIN"] = str(self.fake)
        e.update(env or {})
        return run_env("flowy-spec-lint", str(self.feat), *args, cwd=self.tmp, env=e)

    def result(self):
        return json.loads((self.feat / "spec-lint.json").read_text())

    def argv(self):
        self.assertTrue((self.tmp / "argv").exists(), "model was not called")
        return (self.tmp / "argv").read_text().splitlines()

    def test_findings_printed_and_saved(self):
        fs = [finding("vague", "AC-1", "no observable result", "name the status"),
              finding("missing", "-", "no limit case", "add AC for 0 items")]
        self.answer(fs)
        code, out, err = self.run_lint()
        self.assertEqual(code, 1, err)
        self.assertEqual(out, ["vague AC-1: no observable result | fix: name the status",
                               "missing -: no limit case | fix: add AC for 0 items"])
        r = self.result()
        self.assertEqual(r["model"], "claude-haiku-5-5")
        self.assertTrue(r["at"])
        self.assertEqual(r["findings"], fs)
        self.assertEqual(r["dropped"], 0)

    def test_long_multiline_text_cut(self):
        text = "a\n  b " + "x" * 300
        fix = "y" * 200
        self.answer([finding(text=text, fix=fix)])
        code, out, err = self.run_lint()
        self.assertEqual(code, 1, err)
        self.assertEqual(len(out), 1)
        head, fixpart = out[0].split(" | fix: ")
        t = head.split(": ", 1)[1]
        self.assertTrue(t.startswith("a b x"))
        self.assertEqual(len(t), 200)
        self.assertEqual(len(fixpart), 120)
        f = self.result()["findings"][0]
        self.assertEqual(f["text"], text)
        self.assertEqual(f["fix"], fix)

    def test_no_findings_pass(self):
        self.answer([])
        code, out, err = self.run_lint()
        self.assertEqual(code, 0, err)
        self.assertEqual(out, ["PASS no findings"])
        self.assertEqual(self.result()["findings"], [])

    def test_invalid_and_surplus_dropped(self):
        items = [finding(text=f"t{i}") for i in range(12)]
        items += ["str", finding(kind="style"), finding(ref="AC-9")]
        self.answer(items)
        code, out, err = self.run_lint()
        self.assertEqual(code, 1, err)
        self.assertEqual(len(out), 10)
        for i, line in enumerate(out):
            self.assertIn(f": t{i} |", line)
        r = self.result()
        self.assertEqual(len(r["findings"]), 10)
        self.assertEqual(r["dropped"], 5)

    def test_fenced_answer_with_brackets(self):
        self.answer("See [x] below.\n```json\n"
                    '[{"kind":"conflict","ref":"AC-2","text":"t","fix":"f"}]\n```\n')
        code, out, err = self.run_lint()
        self.assertEqual(code, 1, err)
        self.assertEqual(out, ["conflict AC-2: t | fix: f"])

    def test_model_call_args_env_and_prompt(self):
        code, out, err = self.run_lint()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.argv(), ["-p", "--model", "claude-haiku-5-5", "--tools", "", "--strict-mcp-config"])
        self.assertTrue((self.tmp / "env").exists())
        self.assertEqual((self.tmp / "env").read_text().splitlines(), [str(self.feat.resolve()), "spec-lint"])
        self.assertTrue((self.tmp / "stdin").exists())
        stdin = (self.tmp / "stdin").read_text()
        self.assertIn("- **AC-1** a", stdin)
        self.assertIn("- In: x", stdin)
        self.assertNotIn("OLD-RESOLUTION", stdin)

    def test_model_from_workspace_yaml(self):
        (self.tmp / "flowy.yaml").write_text("agents:\n  spec_lint: {provider: claude, model: m-yaml}\n")
        code, out, err = self.run_lint()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.argv()[1:3], ["--model", "m-yaml"])
        self.assertEqual(out, ["PASS no findings"])
        self.assertEqual(self.result()["model"], "m-yaml")

    def test_model_null_defaults(self):
        (self.tmp / "flowy.yaml").write_text("agents:\n  spec_lint: {provider: null, model: null}\n")
        code, out, err = self.run_lint()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.argv()[1:3], ["--model", "claude-haiku-5-5"])

    def test_model_override(self):
        (self.tmp / "flowy.yaml").write_text("agents:\n  spec_lint: {provider: claude, model: m-yaml}\n")
        code, out, err = self.run_lint("--model", "m-cli")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.argv()[1:3], ["--model", "m-cli"])

    def test_missing_specs_error(self):
        (self.feat / "0_specs.md").unlink()
        code, out, err = self.run_lint()
        self.assertEqual(code, 2)
        self.assertEqual(out, [])
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertTrue(err.startswith("ERROR"), err)
        self.assertFalse((self.tmp / "argv").exists())
        self.assertFalse((self.feat / "spec-lint.json").exists())

    def test_missing_binary_error(self):
        code, out, err = self.run_lint(env={"FLOWY_CLAUDE_BIN": str(self.tmp / "nope")})
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("ERROR"), err)
        self.assertNotIn("Traceback", err)

    def test_model_failure_keeps_previous_json(self):
        (self.feat / "spec-lint.json").write_text('{"old":1}')
        (self.tmp / "code").write_text("3")
        code, out, err = self.run_lint()
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("ERROR"), err)
        self.assertEqual(self.result(), {"old": 1})

    def test_unparsable_answer_error(self):
        self.answer("sorry, no JSON")
        code, out, err = self.run_lint()
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("ERROR"), err)
        self.assertFalse((self.feat / "spec-lint.json").exists())

    def test_timeout_error(self):
        write_exec(self.fake, "#!/bin/sh\nexec sleep 5\n")
        start = time.time()
        code, out, err = self.run_lint(env={"FLOWY_SPEC_LINT_TIMEOUT": "1"})
        self.assertLess(time.time() - start, 4)
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("ERROR"), err)

    def test_provider_none_skips(self):
        (self.tmp / "flowy.yaml").write_text("agents:\n  spec_lint: {provider: none}\n")
        code, out, err = self.run_lint()
        self.assertEqual(code, 0, err)
        self.assertEqual(out, ["SKIP agents.spec_lint.provider is none"])
        self.assertFalse((self.tmp / "argv").exists())
        (self.tmp / "flowy.yaml").unlink()
        code, out, err = self.run_lint("--provider", "none")
        self.assertEqual(code, 0, err)
        self.assertEqual(out, ["SKIP agents.spec_lint.provider is none"])
        self.assertFalse((self.tmp / "argv").exists())

    def test_provider_unsupported_errors(self):
        code, out, err = self.run_lint("--provider", "openai")
        self.assertEqual(code, 2)
        self.assertEqual(err.strip(), "ERROR provider openai not supported (claude | codex | agy | none)")
        self.assertFalse((self.tmp / "argv").exists())

    def test_script_is_executable(self):
        from tests.helpers import BIN
        self.assertTrue((BIN / "flowy-spec-lint").stat().st_mode & stat.S_IXUSR)

    def test_all_invalid_reports_dropped(self):
        self.answer([finding(kind="style"), "junk"])
        code, out, err = self.run_lint()
        self.assertEqual((code, out), (0, ["PASS no valid findings (2 dropped)"]), err)
        self.assertEqual(self.result()["dropped"], 2)

    def test_null_fix_kept_as_empty(self):
        self.answer([{"kind": "vague", "ref": "AC-1", "text": "t", "fix": None}])
        code, out, err = self.run_lint()
        self.assertEqual((code, out), (1, ["vague AC-1: t | fix:"]), err)
        self.assertEqual(self.result()["findings"][0]["fix"], "")
        self.assertEqual(self.result()["dropped"], 0)

    def test_failed_write_leaves_no_tmp(self):
        (self.feat / "spec-lint.json").mkdir()  # os.replace onto a directory fails
        code, out, err = self.run_lint()
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("ERROR"), err)
        self.assertFalse((self.feat / "spec-lint.json.tmp").exists())

    def test_visual_rule_on_the_fixture_spec(self):
        fixture = pathlib.Path(__file__).resolve().parent / "fixtures/spec_lint/visual_0_specs.md"
        (self.feat / "0_specs.md").write_text(fixture.read_text())
        yaml = self.tmp / "flowy.yaml"
        yaml.write_text("design: {reference: {html: ref.html}, size: 100x100}\n")
        code, out, err = self.run_lint()
        self.assertEqual(code, 1, err)
        self.assertEqual(2, len(out), out)
        self.assertTrue(out[0].startswith("visual AC-1:"), out)
        self.assertTrue(out[1].startswith("visual AC-2:"), out)
        self.assertEqual(["AC-1", "AC-2"], [f["ref"] for f in self.result()["findings"]])
        self.assertEqual({"visual"}, {f["kind"] for f in self.result()["findings"]})
        self.assertIn("- visual:", (self.tmp / "stdin").read_text())
        (self.tmp / "stdin").unlink()
        (self.feat / "spec-lint.json").unlink()
        yaml.write_text("design: {reference: {html: ref.html}, size: 100x100}\n"
                        "agents:\n  spec_lint: {provider: none}\n")
        code, out, err = self.run_lint()
        self.assertEqual(code, 1, err)
        self.assertEqual(["visual AC-1", "visual AC-2"], [l.split(":")[0] for l in out], out)
        self.assertFalse((self.tmp / "stdin").exists(), "model was called")
        yaml.unlink()
        (self.feat / "spec-lint.json").unlink(missing_ok=True)
        code, out, err = self.run_lint()
        self.assertEqual((code, out), (0, ["PASS no findings"]), err)
        self.assertNotIn("- visual:", (self.tmp / "stdin").read_text())

    def test_bad_timeout_falls_back_to_default(self):
        for bad in ("abc", "0", "-5", "nan"):
            with self.subTest(bad=bad):
                code, out, err = self.run_lint(env={"FLOWY_SPEC_LINT_TIMEOUT": bad})
                self.assertEqual((code, out), (0, ["PASS no findings"]), err)


def load_lint():
    loader = importlib.machinery.SourceFileLoader("flowy_spec_lint_visual", str(pathlib.Path(__file__).resolve().parent.parent / "bin/flowy-spec-lint"))
    spec = importlib.util.spec_from_loader("flowy_spec_lint_visual", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class VisualRuleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_lint()

    @staticmethod
    def spec(text):
        return f"# Specs\n## Acceptance criteria\n- **AC-1** {text}\n## Scope\n- In: x\n"

    def test_visual_phrases(self):
        flag = ["The work screen matches the mockup", "The panel looks like the Figma export",
                "The page is identical to the reference", "The header looks the same as in the screenshot",
                "The developer compares the screen with the mockup by eye",
                "A screenshot of the screen is attached in the PR", "Visual comparison with Figma is a PR step"]
        ok = ["The command prints one line", "The branch name matches `feature/*`",
              "A path that matches `design.paths` is listed", "The developer compares the two hashes manually",
              "The draft PR body has a `## Visual check` section with one row per screen",
              "`diff.png` shows the pixels that differ from the reference"]
        for text in flag:
            with self.subTest("flag", text=text):
                out = self.mod.visual_findings(self.spec(text))
                self.assertEqual(1, len(out), out)
                self.assertEqual(("visual", "AC-1"), (out[0]["kind"], out[0]["ref"]))
                self.assertIn("screen <name>: diff ≤ <score>", out[0]["fix"])
                self.assertTrue(out[0]["text"].strip())
            for tail in (": screen work: diff ≤ 0.05", ": screen work: diff <= 0.05"):
                with self.subTest("checked", text=text + tail):
                    self.assertEqual([], self.mod.visual_findings(self.spec(text + tail)))
        for text in ok:
            with self.subTest("pass", text=text):
                self.assertEqual([], self.mod.visual_findings(self.spec(text)))

    def test_reference_comparison_by_eye_and_hash_negative(self):
        m = self.mod
        self.assertEqual(1, len(m.visual_findings(self.spec("The reviewer compares the rendered screen to the reference by eye"))))
        self.assertEqual([], m.visual_findings(self.spec("The reviewer compares the two hashes manually")))

    def test_prompt_and_kinds_follow_the_design_switch(self):
        m = self.mod
        self.assertEqual(m.PROMPT, m.build_prompt(False))
        on = m.build_prompt(True)
        lines = on.splitlines()
        extra = [l for l in lines if l.startswith("- visual:")]
        self.assertEqual(1, len(extra), on)
        self.assertEqual(m.PROMPT.splitlines(), [l for l in lines if l not in extra])
        self.assertLess(lines.index(extra[0]), next(i for i, l in enumerate(lines) if l.startswith('"ref" is')))
        self.assertIn("screen <name>: diff ≤ <score>", extra[0])
        item = [finding("visual", "AC-1")]
        self.assertEqual(([], 1), m.validate(item, {"AC-1"}, m.KINDS))
        self.assertEqual((item, 0), m.validate(item, {"AC-1"}, m.KINDS + ("visual",)))


class YamlPathFallbackTest(unittest.TestCase):
    """flowy.yaml is found through `flowy ws dir` when the feature folder is not under <ws>/features."""

    def test_workspace_fallback(self):
        loader = importlib.machinery.SourceFileLoader("flowy_spec_lint", str(pathlib.Path(__file__).resolve().parent.parent / "bin/flowy-spec-lint"))
        spec = importlib.util.spec_from_loader("flowy_spec_lint", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as t:
            root = pathlib.Path(t).resolve()
            ws = root / "ws"
            ws.mkdir()
            (ws / "flowy.yaml").write_text("agents:\n  spec_lint: {provider: claude, model: m-ws}\n")
            loose = root / "elsewhere" / "feat"
            loose.mkdir(parents=True)
            mod.ws = lambda key: str(ws) if key == "dir" else ""
            path = mod.yaml_path(loose)
            self.assertEqual(path, ws / "flowy.yaml")
            self.assertEqual(mod.role_config(path)["model"], "m-ws")
            mod.ws = lambda key: ""
            self.assertIsNone(mod.yaml_path(loose))



if __name__ == "__main__":
    unittest.main()
