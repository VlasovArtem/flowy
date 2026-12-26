"""Small deterministic adapters for decision tests that otherwise need time or external calls."""


def flow(step="red", attempt=1):
    return {"attempt": attempt, "step": step}


def task(stage="todo", attempt=0, runner=None, step=None, run=None, note=None, flow_attempt=None):
    out = {"stage": stage}
    if attempt:
        out["attempt"] = attempt
    if runner:
        out["runner"] = runner
    if step:
        out["flow"] = flow(step, attempt if flow_attempt is None else flow_attempt)
    if run:
        out["run"] = run
    if note:
        out["note"] = note
    return out


def request(rid, kind, n, seen=None, status="open", **payload):
    if seen is not None:
        payload["seen"] = seen
    return {"id": rid, "kind": kind, "payload": {"task": n, **payload}, "status": status}


def schedule_state(tasks, stage="in-progress", needs=(), requests=()):
    return {"stage": stage, "needs": [{"id": i} for i in needs], "requests": list(requests),
            "tasks": {str(n): t for n, t in tasks.items()}}


class FakeClock:
    def __init__(self, now=0.0):
        self.now = float(now)

    def monotonic(self):
        return self.now

    def advance(self, seconds):
        self.now += max(0.0, float(seconds))

    def sleep(self, seconds):
        self.advance(seconds)


class ScriptedAdapter:
    """Record calls and return or raise each scripted response in order."""
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if not self.responses:
            raise AssertionError("unexpected adapter call")
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response(*args, **kwargs) if callable(response) else response


class FakeAgent(ScriptedAdapter):
    """Agent result source for direct coordinator/decision tests."""


class FakeSessionAdapter(ScriptedAdapter):
    """Scripted process/session liveness lookup."""


class FakeCommandAdapter(ScriptedAdapter):
    """Scripted command boundary with an ordered call log."""
