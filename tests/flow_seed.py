"""Seeds a task's flow for the flowy-action tests: the state `flow-start` and `decide` stored, written by the test.

The helpers take the test case as `self` (an EventCase) and are borrowed as methods by the action tests."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import sys
from unittest import mock

from tests.helpers import BIN
SCRIPT = str(BIN / "flowy-state")

sys.path.insert(0, str(BIN))
import flowy_events  # noqa: E402
import flowy_flow  # noqa: E402

CONFIG = {"timeout": 30, "max_actions": 50, "checks": ["lint", "unit"], "reviewers": ["a", "b"]}
TO_CHECKS = ("branch-ready", "tests-written", "red-ok", "committed", "implemented", "generated")
GATE_OK = {"result": "GATE-OK"}
TS = "2026-12-19T10:00:00"


def load_state_script():
    """bin/flowy-state as a module, to inject crashes in process."""
    loader = importlib.machinery.SourceFileLoader("flowy_state_script", str(BIN / "flowy-state"))
    spec = importlib.util.spec_from_loader("flowy_state_script", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def task(self, n="1"):
    return self.state()["tasks"][n]


def flow(self, n="1"):
    return task(self, n)["flow"]


def open_actions(self, n="1"):
    return flow(self, n)["open"]


def action(self, kind, n="1", name=None):
    found = [a for a in open_actions(self, n) if a["kind"] == kind and (name is None or a.get("name") == name)]
    self.assertEqual(len(found), 1, open_actions(self, n))
    return found[0]["id"]


def _decision_line(fdir, n, flow_):
    last = flow_["last"]
    return {"v": "1.1", "type": "decision", "id": f"decision-{last['event']}", "feature": flow_.get("feature"),
            "task": n, "attempt": flow_.get("attempt"), **last, "ts": TS}


def start(self, n="1"):
    """A new flow at its first action, as the coordinator stores it; returns the open actions."""
    st = self.state()
    t = st["tasks"][n]
    old = t.get("attempt", 0)
    fresh = {"feature": self.dir.name, "task": n, "attempt": old + 1, "step": "start", "open": [], "count": 0}
    event = {"v": "1.1", "id": flowy_events.action_event_id(n, old + 1, "claim-next"), "feature": self.dir.name,
             "task": n, "attempt": old + 1, "type": "claim-next", "producer": {"role": "flowy-state"},
             "ts": TS, "action": "claim-next", "data": {}}
    new, actions = flowy_flow.decide(fresh, event, CONFIG)
    new["config"] = CONFIG
    new["last"] = {"event": event["id"], "step": new["step"], "actions": [a["id"] for a in actions]}
    t.update(attempt=old + 1, flow=new, updated=TS)
    self.write_state(st)
    flowy_events.append(self.dir, _decision_line(self.dir, n, new))
    return actions


def make(self, type_, action_, data=None, n="1", attempt=None, **extra):
    attempt = task(self, n).get("attempt", 0) if attempt is None else attempt
    slot = "answered" if type_ == "answered" else "result"
    e = {"v": "1.1", "id": flowy_events.action_event_id(n, attempt, action_, slot), "feature": "feat",
         "task": n, "attempt": attempt, "type": type_, "producer": {"role": "script"},
         "ts": TS, "action": action_, "data": {} if data is None else data}
    e.update(extra)
    return e


def decide(self, n="1"):
    """Apply the oldest unhandled event of the task to its flow; the open actions, or None when none is waiting."""
    st = self.state()
    t = st["tasks"][n]
    stored = t["flow"]
    current = {k: v for k, v in stored.items() if k not in ("config", "last", "before")}
    config = stored.get("config")
    events = flowy_events.read_events(self.dir)
    handled = t.get("handled", [])
    event = next((e for e in events if e.get("task") == n and "action" in e and e.get("type") != "decision"
                  and e.get("id") not in handled), None)
    if event is None:
        return None
    if event.get("attempt") != t.get("attempt", 0) or flowy_events.active_flow(t) is None:
        refused = "the flow is not active for this attempt"
    elif event.get("type") == "answered":
        refused = None if flowy_events.waiting_for(t, event["action"]) else "no answer is expected"
    else:
        refused = None if flowy_events.open_action(t, event["action"]) else "the action is not open"
    actions = []
    if refused:
        new = dict(stored)
    else:
        try:
            new, actions = flowy_flow.decide(current, event, config)
        except (ValueError, RecursionError):
            new = dict(current, step="blocked", reason="invalid event data", open=[])
        new["config"] = config
        if new["step"] in ("blocked", "failed"):
            new["before"] = current
    last = {"event": event.get("id"), "step": new["step"], "actions": [a["id"] for a in actions]}
    if refused:
        last["refused"] = refused
    elif new["step"] in ("blocked", "failed") and new.get("reason"):
        last["reason"] = new["reason"]
    new["last"] = last
    t.setdefault("handled", []).append(event.get("id"))
    t.update(flow=new, updated=TS)
    self.write_state(st)
    flowy_events.append(self.dir, _decision_line(self.dir, n, new))
    return actions


def step(self, type_, action_, data=None, n="1"):
    self.accept(make(self, type_, action_, data, n=n))
    return decide(self, n)


def to_checks(self, n="1"):
    start(self, n)
    for type_ in TO_CHECKS:
        self.assertEqual(len(open_actions(self, n)), 1)
        step(self, type_, open_actions(self, n)[0]["id"], n=n)
    self.assertEqual([a["kind"] for a in open_actions(self, n)], ["check", "check"])


def to_gate(self, n="1"):
    to_checks(self, n)
    for name in ("lint", "unit"):
        step(self, "checks-passed", action(self, "check", n, name), GATE_OK, n=n)


def to_reviews(self, n="1"):
    to_gate(self, n)
    step(self, "checks-passed", action(self, "gate", n), GATE_OK, n=n)
    step(self, "committed", action(self, "commit", n), n=n)
    self.assertEqual([a["kind"] for a in open_actions(self, n)], ["review", "review"])


def logged(self):
    return [json.loads(line) for line in self.log_lines()]


def decisions(self, event_id=None):
    return [e for e in logged(self)
            if e.get("type") == "decision" and (event_id is None or e.get("event") == event_id)]


def action_events(self):
    return [e for e in logged(self) if "action" in e and e.get("type") != "decision"]


def in_process(self, module, *args, feature_dir=None):
    out = io.StringIO()
    argv = [SCRIPT, str(feature_dir or self.dir), *args]
    with mock.patch.dict(os.environ, self.env), mock.patch.object(sys, "argv", argv), \
            contextlib.redirect_stdout(out):
        module.main()
    return out.getvalue()
