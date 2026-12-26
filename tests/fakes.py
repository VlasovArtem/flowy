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


# --- Shared state builders (ADR 0025): every call returns fresh, independent mutable data. ---

DEFAULT_FEATURE = "100_feature"
DEFAULT_TIME = "2026-01-01T00:00:00Z"


def feature_state(tasks=None, stage="in-progress", feature=DEFAULT_FEATURE, **extra):
    """A feature state.json as a dict; `tasks` is {n: task dict} (see `task`), default no tasks."""
    out = {"feature": feature, "stage": stage, "needs": [], "requests": [],
           "tasks": {str(n): dict(t) for n, t in (tasks or {}).items()}}
    out.update(extra)
    return out


def task_state(n=1, stage="todo", depends=(), pr=None, **kw):
    """One task entry (see `task`) with its number, dependencies and optional PR; independent lists."""
    out = task(stage=stage, **kw)
    out["n"] = n
    out["depends"] = list(depends)
    if pr is not None:
        out["pr"] = pr
    return out


def event(kind="note", n=None, at=DEFAULT_TIME, **data):
    """One event-log record with a fixed timestamp."""
    out = {"at": at, "kind": kind}
    if n is not None:
        out["task"] = n
    out.update(data)
    return out


def agent_state(kind="implement", n=1, status="running", pid=None, session=None, **extra):
    """An agent record: the kind it runs for task `n`, its status, optional process id and session name."""
    out = {"kind": kind, "task": n, "status": status}
    if pid is not None:
        out["pid"] = pid
    if session is not None:
        out["session"] = session
    out.update(extra)
    return out
