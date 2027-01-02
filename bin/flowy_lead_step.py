#!/usr/bin/env python3
"""flowy lead: the pure step function of the run (task 3 of 873). Stub: the logic is not written yet."""


def new_state(plan, now):
    return {"run": plan.get("run"), "status": "running", "started": now,
            "issues": {str(i["number"]): {"status": "todo"} for i in plan.get("issues", [])},
            "outbox": [], "seq": 0, "reruns": {}, "stopped": None}


def step(state, event, now, plan):
    return state, [], []


def active_work(feature):
    return False


def issue_ready(state, plan, n):
    return False
