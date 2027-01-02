#!/usr/bin/env python3
"""flowy lead run: the loop that gathers facts, calls `flowy_lead_step.step` and runs its commands (task 4 of 873).

Stubs: the bodies come with the code of the task."""
import pathlib
import sys

NOT_IMPLEMENTED = "flowy lead run: not implemented"


def feature_facts(ws_dir, ticket, known=None):
    return {"folder": None, "stage": None, "tasks": {}, "all_tasks_merged": False, "partial_plan": False}


def pr_facts(gh, repo, pr):
    return {"pr": pr, "state": None, "head": None, "draft": False, "ci": None, "run": None, "attempt": None,
            "conflict": None, "behind": None}


def execute(cmd, ctx):
    return {"id": cmd.get("id"), "ok": False, "reason": NOT_IMPLEMENTED, "session": None, "name": None}


def run_cost(ws_dir, run_dir, folders):
    return 0.0


class Loop:
    def __init__(self, ws_dir, run, poll=60.0, clock=None, sleep=None):
        self.ws_dir, self.run_name, self.poll, self.clock, self.sleep = ws_dir, run, poll, clock, sleep

    def run(self):
        return None


def main(argv):
    print(NOT_IMPLEMENTED, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
