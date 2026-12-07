import json
import os
import pathlib
import re
import tempfile
import unittest

from tests.helpers import run_env, write

ENV = {k: v for k, v in os.environ.items() if k not in ("FLOWY_WS", "FLOWY_TEMPLATES_DIR")}


def TPL(when="routine config field", uses="2", cost="0.8"):
    fm = ["name: config-field"]
    if when is not None:
        fm.append(f"when: {when}")
    fm += ["not_when: x", "type: feature", "risk: low", "review: fast"]
    if uses is not None:
        fm.append(f"uses: {uses}")
    if cost is not None:
        fm.append(f"cost: {cost}")
    fm.append("precedents: p")
    return "---\n" + "\n".join(fm) + "\n---\n# Template\n"


def PLAN(approach="planned", risk="low", rows=1):
    head = (f"---\nfeature: f1\ntype: feature\napproach: {approach}\nrisk: {risk}\nreview: fast\n---\n"
            "# Plan\n## Tasks\n| # | Task | Depends on | Base | Review | Branch |\n|---|---|---|---|---|---|\n")
    body = "".join(f"| {i} | t | - | main | fast | b{i} |\n" for i in range(1, rows + 1))
    return head + body + "## AC coverage\n"


def REVIEW(*rows):
    return ("# Review: task 1 (fast)\n\n| Sev | Where | Reviewer | Status | Resolution |\n|---|---|---|---|---|\n"
            + "".join(r + "\n" for r in rows))


def jl(*objs):
    return "".join((o if isinstance(o, str) else json.dumps(o)) + "\n" for o in objs)


def miss(feature, template, reason):
    return {"at": "2026-01-01T00:00:00Z", "template": template, "feature": feature, "verdict": "unsure", "reason": reason}


class FlowyTemplatesTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = pathlib.Path(d.name).resolve()
        self.T = self.tmp / "ws" / "templates"
        self.T.mkdir(parents=True)
        self.F = self.tmp / "ws" / "features" / "f1"
        self.F.mkdir(parents=True)

    def go(self, *args):
        return run_env("flowy-templates", *args, cwd=self.tmp, env=ENV)

    def plan(self, text):
        write(self.F, "1_plan.md", text)

    def review(self, text):
        write(self.F, "tasks/1/review.md", text)

    def tpl(self, name, **kw):
        write(self.T, f"{name}.md", TPL(**kw))

    def misses_file(self, *objs):
        write(self.T, ".misses.jsonl", jl(*objs))

    def test_miss_appends_json_line(self):
        self.tpl("config-field")
        first = miss("f0", "config-field", "old")
        self.misses_file(first)
        code, out, err = self.go("miss", "config-field", "--feature", "f1", "--verdict", "unsure",
                                 "--reason", "needs a second table", "--templates", str(self.T))
        self.assertEqual((code, out), (0, ["recorded"]), err)
        lines = (self.T / ".misses.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0]), first)
        rec = json.loads(lines[1])
        self.assertEqual(sorted(rec), sorted(["at", "template", "feature", "verdict", "reason"]))
        self.assertEqual((rec["template"], rec["feature"], rec["verdict"], rec["reason"]),
                         ("config-field", "f1", "unsure", "needs a second table"))
        self.assertRegex(rec["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_miss_escapes_and_adds_missing_newline(self):
        self.tpl("config-field")
        write(self.T, ".misses.jsonl", '{"x":1}')
        reason = 'say "hi"\nback\\slash'
        code, out, err = self.go("miss", "config-field", "--feature", "f1", "--verdict", "yes",
                                 "--reason", reason, "--templates", str(self.T))
        self.assertEqual(code, 0, err)
        lines = (self.T / ".misses.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 2)
        parsed = [json.loads(l) for l in lines]
        self.assertEqual(parsed[1]["reason"], reason)

    def test_miss_rejects_bad_input(self):
        self.tpl("config-field")
        base = ["--feature", "f1", "--verdict", "unsure", "--reason", "r"]

        def args(name="config-field", **over):
            d = {"--feature": "f1", "--verdict": "unsure", "--reason": "r"}
            d.update(over)
            return ["miss", name] + [x for kv in d.items() for x in kv] + ["--templates", str(self.T)]

        cases = {
            "unknown template": args("nope"),
            "bad name": args("../x"),
            "bad verdict": args(**{"--verdict": "no"}),
            "blank reason": args(**{"--reason": "  "}),
            "empty feature": args(**{"--feature": ""}),
        }
        for label, a in cases.items():
            with self.subTest(label):
                code, out, err = self.go(*a)
                self.assertEqual(code, 2, err)
                self.assertEqual(out, [])
                self.assertEqual(len(err.strip().splitlines()), 1, err)
                self.assertTrue(err.startswith("ERROR"), err)
                self.assertNotIn("Traceback", err)
                self.assertFalse((self.T / ".misses.jsonl").exists())

    def test_list_lines(self):
        self.tpl("b-two", when="two", uses="1", cost="1.5")
        self.tpl("a-one", when="one", uses="0", cost="unknown")
        write(self.T, ".misses.jsonl", jl(miss("f1", "a-one", "x"), "not json", miss("f2", "a-one", "y"),
                                          miss("f1", "b-two", "z")))
        code, out, err = self.go("list", "--templates", str(self.T))
        self.assertEqual(code, 0, err)
        self.assertEqual(out, ["a-one | one | uses 0 | avg $unknown | misses 2",
                               "b-two | two | uses 1 | avg $1.50 | misses 1"])

    def test_list_no_templates(self):
        for t in (self.T, self.tmp / "missing"):
            with self.subTest(str(t)):
                code, out, err = self.go("list", "--templates", str(t))
                self.assertEqual((code, out), (0, ["no templates"]), err)

    def test_list_odd_frontmatter(self):
        write(self.T, "no-uses.md", TPL(uses=None, cost=None))
        write(self.T, "plain.md", "just text")
        code, out, err = self.go("list", "--templates", str(self.T))
        self.assertEqual(code, 0, err)
        self.assertEqual(out, ["no-uses | routine config field | uses 0 | avg $unknown | misses 0",
                               "plain | unreadable frontmatter | uses 0 | avg $unknown | misses 0"])

    def offer(self):
        return self.go("offer", str(self.F))

    def test_offer_save(self):
        self.plan(PLAN())
        self.assertEqual(self.offer()[:2], (0, ["SAVE 1"]))
        self.review(REVIEW("| minor | a | r | ACCEPTED | x |", "| major | b | r | DROPPED | x |"))
        self.assertEqual(self.offer()[:2], (0, ["SAVE 1"]))
        self.plan(PLAN(risk="medium"))
        self.assertEqual(self.offer()[:2], (0, ["SAVE 1"]))

    def test_offer_none_reasons(self):
        cases = [
            ("templated", PLAN(approach="template config-field"), None),
            ("risk high", PLAN(risk="high"), None),
            ("more than one task", PLAN(rows=2), None),
            ("no task rows", PLAN(rows=0), None),
            ("accepted critical/major finding", PLAN(), REVIEW("| major | a | r | ACCEPTED | x |")),
        ]
        for cause, plan, rev in cases:
            with self.subTest(cause):
                self.plan(plan)
                rf = self.F / "tasks/1/review.md"
                if rf.exists():
                    rf.unlink()
                if rev:
                    self.review(rev)
                code, out, err = self.offer()
                self.assertEqual(code, 0, err)
                self.assertEqual(len(out), 1, out)
                self.assertTrue(out[0].startswith("NONE "), out)
                self.assertIn(cause, out[0])

    def test_offer_errors(self):
        good = PLAN()
        cases = {
            "no plan": None,
            "no risk": good.replace("risk: low\n", ""),
            "bad risk": good.replace("risk: low", "risk: severe"),
            "no tasks heading": good.replace("## Tasks", "## Other"),
        }
        for label, plan in cases.items():
            with self.subTest(label):
                p = self.F / "1_plan.md"
                if p.exists():
                    p.unlink()
                if plan is not None:
                    self.plan(plan)
                code, out, err = self.offer()
                self.assertEqual(code, 2, err)
                self.assertTrue(err.startswith("ERROR"), err)
                self.assertNotIn("Traceback", err)

    def test_offer_update_candidates(self):
        for n in ("config-field", "other", "t4"):
            self.tpl(n)
        self.misses_file(
            miss("f1", "config-field", "first"),
            miss("f2", "other", "elsewhere"),
            miss("f1", "config-field", "second"),
            miss("f1", "other", "third"),
            miss("f1", "gone", "x"),
            miss("f1", "t4", "fourth"),
        )
        self.plan(PLAN())
        code, out, err = self.offer()
        self.assertEqual(code, 0, err)
        self.assertEqual(out, ["SAVE 1", "UPDATE-CANDIDATE t4: fourth", "UPDATE-CANDIDATE other: third",
                               "UPDATE-CANDIDATE config-field: second"])
        self.plan(PLAN(risk="high"))
        code, out, err = self.offer()
        self.assertEqual(code, 0, err)
        self.assertEqual(out, ["UPDATE-CANDIDATE t4: fourth", "UPDATE-CANDIDATE other: third",
                               "UPDATE-CANDIDATE config-field: second"])

    def test_errors_exit_2_without_traceback(self):
        code, out, err = self.go()
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", err)
        code, out, err = self.go("offer", str(self.tmp / "does-not-exist"))
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", err)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertTrue(err.startswith("ERROR"), err)


if __name__ == "__main__":
    unittest.main()
