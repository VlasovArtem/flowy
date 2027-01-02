"""A whole feature through step(), in memory (docs/coordinator.md, AC-1, AC-2, AC-4, AC-8).

A tiny driver plays the coordinator loop on a fake disk (the state as JSON text, an inbox, a world that runs
commands and answers with scripted results). With `crash=True` it dies and restarts after every save and before
every command, and runs every command and every input twice; the end state must be the same as without crashes.
"""
import hashlib
import json
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import flowy_commands
from flowy_step import due_inputs, outbox_done, recover, step

CONFIG = {"timeout": 30, "max_actions": 60, "checks": ["lint", "unit"], "reviewers": ["a", "b"]}
BASE = datetime(2026, 12, 27, 14, 0, 0)

PASS = {"branch": ("branch-ready", {}), "tests": ("tests-written", {}), "red": ("red-ok", {}),
        "commit-tests": ("committed", {}), "implement": ("implemented", {}), "generate": ("generated", {}),
        "check": ("checks-passed", {}), "gate": ("checks-passed", {"result": "GATE-OK"}),
        "fix": ("fixed", {"unresolved": []}), "commit": ("committed", {}), "review": ("review-done", {"findings": []}),
        "ci": ("ci-passed", {}), "final": ("final-checked", {"ok": True}), "pr-fix": ("pr-fixed", {"changed": False}),
        "ship": ("shipped", {"pr": 0}), "decider": ("decided", {"decision": "ask", "text": "which fixture?"})}


def feature(tasks, **extra):
    state = {"feature": "f", "stage": "in-progress", "needs": [], "requests": [],
             "tasks": {str(n): dict({"stage": "todo", "attempt": 0}, **fields) for n, fields in tasks.items()},
             "coordinator": {"seen": [], "outbox": [], "timers": [], "seq": 0, "config": CONFIG, "cap": 2}}
    state.update(extra)
    return state


def iso(counter):
    return (BASE + timedelta(seconds=counter)).isoformat(timespec="seconds")


class Sim:
    """The loop of docs/coordinator.md section 1 on a fake disk: everything the loop knows is in `disk`."""

    def __init__(self, state, crash=False, lose=(), drop=(), request_round=False):
        self.disk = {"state": json.dumps(state, sort_keys=True), "inbox": {}, "clock": 0, "claims": []}
        self.crash, self.lose, self.drop = crash, set(lose), set(drop)
        self.handled, self.recovering = [], bool(drop)
        self.restarts, self.log, self.notified = 0, [], []
        self.max_running, self.dep_stage_at_launch = 0, {}
        self.polls, self.feature_prs, self.inflight = {}, [], []
        self.request_round, self.round_requested = request_round, False

    # -- the disk
    def load(self):
        return json.loads(self.disk["state"])

    def save(self, state):
        self.disk["state"] = json.dumps(state, sort_keys=True)
        running = sum(1 for t in state["tasks"].values()
                      if isinstance(t.get("flow"), dict) and t["flow"].get("attempt") == t.get("attempt")
                      and t["flow"].get("step") not in ("done", "blocked", "failed"))
        self.max_running = max(self.max_running, running)

    def put(self, event):
        self.disk["clock"] += 1
        name = f"{self.disk['clock']:020d}-{event['id']}.json"
        self.disk["inbox"][name] = json.dumps(event)
        return self.disk["clock"]

    def restart(self):
        if self.crash:
            self.restarts += 1  # everything is read again from `disk`: nothing else survives

    # -- the world: runs commands, answers with scripted results
    def envelope(self, id_, type_, task, attempt, **data):
        return {"v": "coord-1", "id": id_, "type": type_, "feature": "f", "task": task, "attempt": attempt,
                "ts": iso(self.disk["clock"]), "data": data}

    def execute(self, cmd):
        self.log.append(cmd["id"])
        if cmd["type"] == "launch":
            if cmd["action"] in self.drop:  # the command is lost before the wrapper claims anything
                return
            if cmd["action"] in self.disk["claims"]:
                return  # the claim exists: a second launch does nothing
            self.disk["claims"].append(cmd["action"])
            state = self.load()
            deps = state["tasks"][cmd["task"]].get("depends", [])
            self.dep_stage_at_launch.setdefault(cmd["task"], [state["tasks"][str(d)]["stage"] for d in deps])
            self.respond(cmd)
        elif cmd["type"] == "poll-pr":  # the background action: one scripted observation per poll, or a gh failure
            script = self.polls.get(cmd["task"])
            if script:
                obs = script.pop(0)
                if obs is not None:  # the helper is still running: the loop is busy until its input has landed
                    self.inflight.append(flowy_commands.pr_input(
                        "f", cmd["task"], self.load()["tasks"][cmd["task"]]["attempt"], cmd["pr"], obs, iso(0)))
        elif cmd["type"] == "feature-pr":
            self.feature_prs.append(cmd["id"])
        elif cmd["type"] == "wrapup":  # the helper's result input (once per attempt: a repeat is the same input)
            self.put({"v": "coord-1", "id": f"wrapup-{cmd['signature']}-{cmd['attempt']}", "type": "state-change",
                      "feature": "f", "ts": iso(self.disk["clock"]),
                      "data": {"op": "wrapup", "signature": cmd["signature"], "attempt": cmd["attempt"],
                               "ok": True, "report": "report.md"}})
        elif cmd["type"] == "notify":
            need = cmd["need"]
            if need["id"] in self.notified:
                return
            self.notified.append(need["id"])
            if need.get("kind") == "question":
                task = self.load()["tasks"][need["task"]]
                self.put(self.envelope(f"ans-{need['id']}", "answer", need["task"], task["attempt"],
                                       action=need["id"], k=1, text="use the shared fixture"))

    def respond(self, cmd):
        n, kind, aid, attempt = cmd["task"], cmd["kind"], cmd["action"], cmd["attempt"]
        typ, data = PASS[kind]
        if kind == "implement" and n == "1" and "answer" not in cmd:
            typ, data = "question", {"text": "which fixture?"}
        if kind == "check" and n == "2" and cmd["name"] == "lint" and not cmd.get("targeted") and attempt == 1:
            typ, data = "checks-failed", {"failed": ["lint"]}
        if kind == "ship":
            typ, data = "shipped", {"pr": 100 + int(n)}
        if aid in self.lose:  # a result that names an action that is not open
            aid = aid + "-lost"
        digest = hashlib.sha256(cmd["action"].encode()).hexdigest()[:16]  # the id rule of docs/coordinator.md
        self.put(self.envelope(f"t{n}-a{attempt}-{digest}", "result", n, attempt, action=aid, type=typ, data=data))
        if kind == "final":
            ci = "failed" if (n == "1" and attempt == 1) else "passed"
            obs = {"pr": 100 + int(n), "state": "open" if ci == "failed" else "merged", "head": f"h{attempt}",
                   "ci": ci, "unresolved": 0}
            self.put(self.envelope(f"pr-{n}-{obs['pr']}-{attempt:016x}", "pr-state", n, attempt, **obs))

    def ask_for_round(self):
        """The developer asks for the PR round of task 1 once its failed CI is stored and its flow is done."""
        if not self.request_round or self.round_requested:
            return
        one = self.load()["tasks"]["1"]
        flow = one.get("flow") or {}
        if (one.get("pr_state") or {}).get("ci") == "failed" and flow.get("step") == "done" and one["attempt"] == 1:
            self.round_requested = True
            self.put({"v": "coord-1", "id": "req-round-1", "type": "request", "feature": "f",
                      "ts": iso(self.disk["clock"]),
                      "data": {"kind": "start-task",
                               "payload": {"task": 1, "pr_round": {"round": 1, "only": [], "ci": True,
                                                                   "id": "round-1", "checks": ["unit"]}}}})

    # -- the loop
    def run(self, limit=400):
        for _ in range(limit):
            state = self.load()
            self.restart()
            outbox = state["coordinator"]["outbox"]
            if outbox:
                cmd = outbox[0]
                self.execute(cmd)
                if self.crash:
                    self.restart()
                    self.execute(cmd)  # died before the outbox was saved: it runs again
                self.save(outbox_done(self.load(), [cmd["id"]]))
                continue
            if self.disk["inbox"]:
                name = sorted(self.disk["inbox"])[0]
                event = json.loads(self.disk["inbox"][name])
                now = iso(int(name[:20]))
                if self.crash:
                    step(state, event, now)  # died before the save: nothing happened, the work is redone
                    self.restart()
                new, commands = step(state, event, now)
                self.handled.append((event, now))
                self.save(new)
                self.restart()
                if self.crash:
                    again, none = step(self.load(), event, now)  # died before the delete: read again
                    self.assertSame(again, self.load(), none)
                del self.disk["inbox"][name]
                self.ask_for_round()
                continue
            if self.inflight:  # idle but a helper runs: the loop waits for its input
                self.put(self.inflight.pop(0))
                continue
            if self.recovering:  # idle after a restart: compare open actions with their claims
                facts = {a["id"]: {"claim": a["id"] in self.disk["claims"], "alive": False, "result": None,
                                   "age": 0}
                         for t in state["tasks"].values() for a in (t.get("flow") or {}).get("open", [])}
                self.disk["clock"] += 1
                self.drop.clear()  # the restart: launches work again
                self.recovering = False  # the restart happens once
                new, commands = recover(state, facts, iso(self.disk["clock"]))
                if commands:
                    self.save(new)
                    continue
            if state["coordinator"]["timers"]:  # idle: let the clock reach the timers
                self.disk["clock"] += 31
                for event in due_inputs(state, iso(self.disk["clock"])):
                    self.put(event)
                continue
            return self.load()
        raise AssertionError("the loop does not end")

    @staticmethod
    def assertSame(again, saved, none):
        if again != saved or none != []:
            raise AssertionError("a replay changed the state or returned commands")


def tasks3():
    return feature({1: {}, 2: {}, 3: {"depends": [1]}})


def kick(sim):
    sim.put({"v": "coord-1", "id": "sc-start", "type": "state-change", "feature": "f", "ts": iso(0),
             "data": {"op": "phase", "phase": "running"}})
    return sim


class FeatureRunTest(unittest.TestCase):
    def finish(self, crash=False, lose=()):
        sim = kick(Sim(tasks3(), crash, lose, request_round=True))
        return sim, sim.run()

    def test_a_feature_runs_to_the_end(self):
        sim, state = self.finish()
        self.assertEqual([t["stage"] for t in state["tasks"].values()], ["merged"] * 3)
        self.assertEqual(sim.max_running, 2)  # two parallel tasks, never more than the cap
        self.assertEqual(sim.dep_stage_at_launch["3"], ["merged"])  # the dependent task starts after the merge
        self.assertEqual(sim.dep_stage_at_launch["1"] + sim.dep_stage_at_launch["2"], [])
        self.assertEqual((state["coordinator"]["outbox"], state["coordinator"]["timers"], sim.disk["inbox"]),
                         ([], [], {}))

    def test_the_question_the_failure_and_the_pr_round_are_handled(self):
        sim, state = self.finish()
        self.assertEqual(len([n for n in sim.notified if not n.startswith("wrapup-")]), 1)  # one question need, for task 1
        self.assertEqual(len([n for n in sim.notified if n.startswith("wrapup-")]), 1)  # one wrap-up notice
        self.assertEqual(state["needs"], [])  # answered and closed
        one, two = state["tasks"]["1"], state["tasks"]["2"]
        self.assertEqual(one["attempt"], 2)  # a PR round is a new attempt of the finished flow
        self.assertEqual(one["flow"]["pr_round"],
                         {"round": 1, "only": [], "ci": True, "id": "round-1", "checks": ["unit"]})
        self.assertEqual((one["pr"], one["flow"]["step"]), (101, "done"))
        self.assertEqual((two["attempt"], two["flow"]["fixes"]), (1, 1))  # lint failed once, one fix
        self.assertEqual(state["tasks"]["3"]["attempt"], 1)
        self.assertEqual(state["coordinator"]["seq"], len(state["coordinator"]["seen"]))

    def test_the_run_ends_in_the_same_state_after_restarts(self):
        plain, expected = self.finish()
        crashing, got = self.finish(crash=True)
        self.assertEqual(got, expected)
        self.assertGreater(crashing.restarts, 100)
        self.assertEqual(sorted(set(crashing.log)), sorted(set(plain.log)))  # the same commands, some twice
        self.assertGreater(len(crashing.log), len(plain.log))

    def test_a_lost_result_is_recovered_by_the_action_timeout(self):
        lost = "sc-start-s1.0"  # the branch action of task 1: its result names an action that is not open
        sim, state = self.finish(lose=[lost])
        self.assertEqual([t["stage"] for t in state["tasks"].values()], ["merged"] * 3)
        stops = [c for c in sim.log if c.endswith(".c0") and "timer-to-" in c]
        self.assertEqual(len(stops), 1)
        self.assertTrue(stops[0].startswith("timer-to-sc-start-s1.0-"), stops)  # the timer stopped the action and the flow went on
        self.assertEqual(state["coordinator"]["timers"], [])
        crashing, again = self.finish(crash=True, lose=[lost])
        self.assertEqual(again, state)

    def test_a_lost_launch_is_launched_again_by_recovery(self):
        def scrub(state):
            """Times and the order of arrival differ when a launch is late; nothing else may."""
            def clean(value):
                if isinstance(value, dict):
                    return {k: clean(v) for k, v in value.items() if k not in ("updated", "since", "due",
                                                                              "answered", "started")}
                return [clean(v) for v in value] if isinstance(value, list) else value
            out = clean(state)
            out["coordinator"]["seen"] = sorted(out["coordinator"]["seen"])
            return out
        _, clean_state = self.finish()
        for crash in (False, True):
            with self.subTest(crash=crash):
                sim = kick(Sim(tasks3(), crash, drop=["sc-start-s1.0"], request_round=True))
                state = sim.run()
                self.assertEqual(scrub(state), scrub(clean_state))
                self.assertEqual(sim.log.count("sc-start-s1.0"), 2 if not crash else 4)  # lost, then relaunched
                self.assertEqual(state["coordinator"]["timers"], [])  # no timeout was needed

    def test_every_input_is_a_noop_again_after_later_inputs(self):
        sim, state = self.finish()
        self.assertGreater(len(sim.handled), 50)
        for event, now in sim.handled:
            with self.subTest(event["id"]):
                self.assertEqual(step(state, event, "2030-01-01T00:00:00"), (state, []))

    def test_an_error_in_one_task_blocks_only_that_task(self):
        broken = {"attempt": 1, "stage": "implementation",
                  "flow": {"task": "2", "attempt": 1, "step": "tests", "count": 1, "config": CONFIG,
                           "open": [{"id": "b.0", "kind": "tests", "status": "started", "timeout": 30}]}}
        for crash in (False, True):
            with self.subTest(crash=crash):
                sim = kick(Sim(feature({1: {}, 2: broken}), crash, request_round=True))
                sim.put(sim.envelope("res-b.0", "result", "2", 1, action="b.0", type="tests-written", data={}))
                state = sim.run()
                self.assertEqual((state["tasks"]["1"]["stage"], state["tasks"]["2"]["stage"]), ("merged", "blocked"))
                self.assertEqual([n["id"] for n in state["needs"]], ["stop-2-a1"])
                self.assertEqual(state["tasks"]["2"]["flow"]["step"], "blocked")


def view(state="OPEN", head="h1", updated="2026-12-27T10:00:00Z", rollup=()):
    return {"state": state, "mergedAt": None, "headRefOid": head, "updatedAt": updated,
            "url": "https://github.com/o/r/pull/7", "statusCheckRollup": list(rollup)}


def obs_of(unresolved=0, **kw):
    return flowy_commands.observe(view(**kw), unresolved)


FAILED = [{"__typename": "CheckRun", "name": "unit", "status": "COMPLETED", "conclusion": "FAILURE",
           "detailsUrl": "https://github.com/o/r/actions/runs/9/job/1", "startedAt": "2026-12-27T09:00:00Z"}]


def waiting(**extra):
    """Task 1 waits in PR review (flow done, PR 7); task 2 depends on it."""
    flow = {"feature": "f", "task": "1", "attempt": 1, "step": "done", "open": [], "count": 1, "pr": 7, "config": CONFIG}
    return feature({1: {"stage": "pr-review", "pr": 7, "attempt": 1, "flow": flow}, 2: {"depends": [1]}}, **extra)


def sync_input(sim):
    sim.put({"v": "coord-1", "id": "sc-sync", "type": "state-change", "feature": "f", "ts": iso(0),
             "data": {"op": "sync"}})


class PollRunTest(unittest.TestCase):
    """The PR state comes back as inputs: a merge starts the next task, a close fails the task, a repeat is a no-op."""

    def sim(self, script, crash=False, **extra):
        sim = Sim(waiting(**extra), crash)
        sim.polls = {"1": list(script)}
        sync_input(sim)
        return sim

    def test_a_merge_found_by_a_poll_starts_the_dependent_task(self):
        for crash in (False, True):
            with self.subTest(crash=crash):
                sim = self.sim([obs_of(state="MERGED")], crash)
                state = sim.run()
                self.assertEqual(state["tasks"]["1"]["stage"], "merged")
                self.assertEqual(sim.dep_stage_at_launch["2"], ["merged"])  # task 2 started after the merge
                self.assertEqual(state["tasks"]["2"]["stage"], "merged")
                self.assertEqual(state["coordinator"]["outbox"], [])
                self.assertEqual(sim.disk["inbox"], {})

    def test_the_feature_pr_is_updated_once_a_task_merges(self):
        sim = self.sim([obs_of(state="MERGED")], branch="feature/x", github_repo="o/r")
        sim.run()
        self.assertEqual(len(sim.feature_prs), 2)  # one per merged task, and the PR step is a background command
        self.assertTrue(all(c.startswith("pr-1-") or c.startswith("pr-2-") for c in sim.feature_prs))

    def test_a_pull_request_closed_unmerged_is_handled_as_sync_does(self):
        sim = self.sim([obs_of(state="CLOSED")])
        state = sim.run()
        one = state["tasks"]["1"]
        self.assertEqual((one["stage"], one["note"]), ("failed", "PR #7 closed unmerged"))  # sync's note
        self.assertEqual(one["flow"]["step"], "done")
        self.assertEqual(state["tasks"]["2"]["stage"], "todo")  # the scheduler refuses a dependency that failed
        self.assertNotIn("2", [c for c in sim.dep_stage_at_launch])

    def test_closed_reopened_and_closed_again_are_three_observations(self):
        ids = [flowy_commands.obs_id("1", 7, obs_of(state=s, updated=u))
               for s, u in (("CLOSED", "t1"), ("OPEN", "t2"), ("CLOSED", "t3"))]
        self.assertEqual(len(set(ids)), 3)

    def test_an_identical_observation_is_a_no_op(self):
        obs = obs_of(rollup=FAILED)
        sim = self.sim([obs, obs])
        first = sim.run()
        sim.put(flowy_commands.pr_input("f", "1", 1, 7, obs, iso(sim.disk["clock"])))  # the same id again
        again = sim.run()
        self.assertEqual(again["coordinator"]["seen"], first["coordinator"]["seen"])
        self.assertEqual(again, first)
        other = flowy_commands.pr_input("f", "1", 1, 7, dict(obs, updated="2026-12-28T00:00:00Z"), iso(0))
        self.assertNotEqual(other["id"], flowy_commands.pr_input("f", "1", 1, 7, obs, iso(0))["id"])
        sim.put(other)  # a harmless GitHub updatedAt change: a new id, but step ignores the same observation
        self.assertEqual(sim.run()["tasks"], first["tasks"])

    def test_a_failed_ci_found_by_a_poll_starts_no_round(self):
        sim = self.sim([obs_of(rollup=FAILED)])
        state = sim.run()
        one = state["tasks"]["1"]
        self.assertEqual((one["attempt"], one["stage"]), (1, "pr-review"))
        self.assertNotIn("pr_round", one["flow"])
        self.assertEqual(one["pr_state"]["ci"], "failed")

    def test_a_gh_failure_changes_nothing_and_the_next_poll_goes_on(self):
        sim = self.sim([None])  # the helper wrote nothing
        before = sim.load()
        after = sim.run()
        self.assertEqual(after["tasks"], before["tasks"])
        self.assertEqual(after["coordinator"]["outbox"], [])
        sim.polls["1"] = [obs_of(state="MERGED")]
        sim.put({"v": "coord-1", "id": "sc-sync-2", "type": "state-change", "feature": "f", "ts": iso(0),
                 "data": {"op": "sync"}})
        self.assertEqual(sim.run()["tasks"]["1"]["stage"], "merged")

    def test_a_restart_polls_without_any_sync(self):
        sim = Sim(waiting(), drop=["none"])  # recovering: the first idle pass is a restart
        sim.polls = {"1": [obs_of(state="MERGED")]}
        state = sim.run()
        self.assertEqual((state["tasks"]["1"]["stage"], state["tasks"]["2"]["stage"]), ("merged", "merged"))


if __name__ == "__main__":
    unittest.main()
