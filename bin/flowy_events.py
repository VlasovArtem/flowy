"""The event envelope and the event log of a feature (<F>/events.jsonl), used by flowy-state.

Event text is data from another agent: it is checked and stored, never run."""
import hashlib, json, os, pathlib, re, sys

import flowy_paths

TYPES = ("done", "failed", "blocked", "question", "escalate")
REQUIRED = ("v", "id", "feature", "task", "attempt", "type", "producer", "ts", "data")
MAX_TEXT = 2000
MAX_BYTES = 16384
MAX_DEPTH = 32  # of nested objects and arrays; the reducer copies its input recursively
ID_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
VERSION_RE = re.compile(r"1\.[0-9]+")
REVISION_RE = re.compile(r"[0-9a-f]{40}")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
SECRET_RE = re.compile(r"ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-ant-[A-Za-z0-9_-]{20,}"
                       r"|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----")
NO_LEGACY_STAGES = ("merged", "released", "closed")
LEGACY_FILES = ("status", "questions.md")
ENDED_STEPS = ("done", "blocked", "failed")  # of a flow
PAUSE_REASON = "paused by the developer"


class EventError(Exception):
    def __init__(self, field, problem, fix):
        super().__init__(f"{field}: {problem}; {fix}")
        self.field, self.problem, self.fix = field, problem, fix


def dumps(event):
    """The line written to the log (without its newline)."""
    return json.dumps(event, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def check_string(value, field):
    # the messages never repeat the value: it may be a credential
    if CONTROL_RE.search(value):
        raise EventError(field, "control character", "send one line")
    if len(value) > MAX_TEXT:
        raise EventError(field, f"over {MAX_TEXT} characters", "shorten it or point to a file in refs")
    if SECRET_RE.search(value):
        raise EventError(field, "looks like a credential", "remove the secret")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise EventError(field, "not valid Unicode", "send UTF-8") from None


def check_strings(event):
    """check_string on every key and value at any depth (iterative: the nesting is the sender's)."""
    todo = [("", event)]
    while todo:
        path, value = todo.pop()
        if isinstance(value, str):
            check_string(value, path or "event")
        elif isinstance(value, dict):
            for k, v in value.items():
                check_string(k, path or "event")  # a bad key is reported on its parent
                todo.append((f"{path}.{k}" if path else k, v))
        elif isinstance(value, list):
            # refs[0] is reported as refs
            todo.extend((path, v) for v in value)


def check_depth(value, field):
    """Raise EventError when `value` nests more than MAX_DEPTH objects and arrays (iterative)."""
    todo = [(value, 1)]
    while todo:
        value, depth = todo.pop()
        if isinstance(value, (dict, list)):
            if depth > MAX_DEPTH:
                raise EventError(field, "nested too deeply", f"use at most {MAX_DEPTH} levels")
            todo.extend((v, depth + 1) for v in (value.values() if isinstance(value, dict) else value))


def check_pr(pr, parse_pr, github_repo):
    fix = "send the PR number or its URL in this repo"
    if type(pr) is int and pr >= 1:
        return
    if not isinstance(pr, str) or not pr:
        raise EventError("data.pr", "not a pull request", fix)
    if not github_repo and not re.fullmatch(r"[0-9]+", pr):
        raise EventError("data.pr", "a URL cannot be checked without github_repo", "send the PR number")
    try:
        parse_pr(pr, github_repo)
    except ValueError:
        raise EventError("data.pr", "not a pull request of this repo", fix) from None


def validate(event, feature, parse_pr, github_repo):
    """Raise EventError unless `event` is a valid envelope of `feature`. Unknown keys are allowed."""
    if not isinstance(event, dict):
        raise EventError("event", "not a JSON object", "send one envelope object")
    for k in REQUIRED:
        if k not in event:
            raise EventError(k, "missing", "add it")
    if not isinstance(event["v"], str) or not VERSION_RE.fullmatch(event["v"]):
        raise EventError("v", "unsupported version", "send major version 1")
    check_strings(event)
    if not isinstance(event["id"], str) or not ID_RE.fullmatch(event["id"]):
        raise EventError("id", "invalid", "use 1-100 of A-Za-z0-9._-")
    if event["feature"] != feature:
        raise EventError("feature", "is not this feature", "send it to its own feature folder")
    if not isinstance(event["task"], str) or not event["task"]:
        raise EventError("task", "not a task number string", 'send it like "1"')
    if type(event["attempt"]) is not int or event["attempt"] < 0:
        raise EventError("attempt", "not an attempt number", "send the task's attempt")
    if event["type"] not in TYPES:
        raise EventError("type", "unknown", f"use one of {' '.join(TYPES)}")
    if not isinstance(event["producer"], dict):
        raise EventError("producer", "not an object", "send role and session")
    if not isinstance(event["ts"], str) or not event["ts"]:
        raise EventError("ts", "not a timestamp", "send ISO 8601")
    check_refs(event)
    data = event["data"]
    if not isinstance(data, dict):
        raise EventError("data", "not an object", "send the fields of the type")
    if event["type"] == "done":
        if not isinstance(data.get("revision"), str) or not REVISION_RE.fullmatch(data["revision"]):
            raise EventError("data.revision", "not a commit id", "send 40 lowercase hex digits")
        if "pr" not in data:
            raise EventError("data.pr", "missing", "add the pull request")
        if "note" in data and not isinstance(data["note"], str):
            raise EventError("data.note", "not a string", "send one line of text or leave it out")
    elif not isinstance(data.get("text"), str) or not data["text"]:
        raise EventError("data.text", "missing", "add one line of text")
    if event["type"] == "question" and (type(data.get("k")) is not int or data["k"] < 1):
        raise EventError("data.k", "not a question number", "send an integer >= 1")
    if "pr" in data:
        check_pr(data["pr"], parse_pr, github_repo)
    check_size(event)


def check_refs(event):
    refs = event.get("refs", [])
    if not isinstance(refs, list) or not all(
            isinstance(r, str) and r and not r.startswith("/") and ".." not in r.split("/") for r in refs):
        raise EventError("refs", "not a list of relative paths", "use paths below the task folder without ..")


def check_size(event):
    try:
        size = len(dumps(event).encode())
    except (ValueError, RecursionError):
        raise EventError("event", "cannot be stored as JSON", "send finite numbers and shallow objects") from None
    if size > MAX_BYTES:
        raise EventError("event", f"over {MAX_BYTES} bytes", "shorten it or point to a file in refs")


SCHEMA_PATH = pathlib.Path(__file__).resolve().parent.parent / "docs" / "event-1.1.schema.json"
SCHEMA_TYPES = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}
SCHEMA_KEYWORDS = {"type", "const", "enum", "pattern", "minLength", "maxLength", "minimum", "required",
                   "properties", "items", "minItems", "allOf", "anyOf", "if", "then", "$ref",
                   "additionalProperties", "$schema", "$defs", "title", "description"}


def check_schema(value, schema, root, path):
    """Raise EventError unless `value` matches `schema`; ValueError on an unknown keyword.

    Only the keywords of the 1.1 event schema are known. The messages never repeat the value."""
    unknown = set(schema) - SCHEMA_KEYWORDS
    if unknown or schema.get("additionalProperties", True) is not True:
        raise ValueError(f"unsupported schema keyword: {' '.join(sorted(unknown)) or 'additionalProperties'}")

    def fail(problem, field=path):
        raise EventError(field or "event", problem, "follow docs/event-1.1.schema.json")

    def below(key):
        return f"{path}.{key}" if path else key

    if "$ref" in schema:
        name = schema["$ref"].removeprefix("#/$defs/")
        check_schema(value, root["$defs"][name], root, path)
    if "type" in schema:
        if schema["type"] not in SCHEMA_TYPES:
            raise ValueError(f"unsupported schema type: {schema['type']}")
        kind = SCHEMA_TYPES[schema["type"]]
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            fail(f"not of type {schema['type']}")
    if "const" in schema and value != schema["const"]:
        fail("not the expected value")
    if "enum" in schema and value not in schema["enum"]:
        fail("not an allowed value")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            fail("too short")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            fail("too long")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            fail("wrong format")
    if "minimum" in schema and type(value) in (int, float) and value < schema["minimum"]:
        fail("too small")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                fail("missing", below(key))
        for key, sub in schema.get("properties", {}).items():
            if key in value:
                check_schema(value[key], sub, root, below(key))
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            fail("too few items")
        if "items" in schema:
            for item in value:  # refs[0] is reported as refs
                check_schema(item, schema["items"], root, path)
    for sub in schema.get("allOf", []):
        check_schema(value, sub, root, path)
    if "anyOf" in schema and not any(_matches(value, sub, root) for sub in schema["anyOf"]):
        fail("matches no allowed form")
    if "if" in schema and _matches(value, schema["if"], root):
        check_schema(value, schema.get("then", {}), root, path)


def _matches(value, schema, root):
    try:
        check_schema(value, schema, root, "")
    except EventError:
        return False
    return True


def validate_action(event, feature, parse_pr, github_repo):
    """Raise EventError unless `event` is a valid 1.1 envelope of `feature`."""
    check_strings(event)
    check_depth(event, "event")
    schema = json.loads(SCHEMA_PATH.read_text())
    check_schema(event, schema, schema, "")
    if event["feature"] != feature:
        raise EventError("feature", "is not this feature", "send it to its own feature folder")
    check_refs(event)
    if "pr" in event["data"]:
        check_pr(event["data"]["pr"], parse_pr, github_repo)
    check_size(event)


def check_data(type_, data):
    """Raise EventError unless `data` keeps the schema rules of an event of type `type_` (names only, never values)."""
    schema = json.loads(SCHEMA_PATH.read_text())
    generic = schema.get("properties", {}).get("data")
    if generic:
        check_schema(data, generic, schema, "data")
    for rule in schema.get("allOf", []):
        if rule.get("if", {}).get("properties", {}).get("type", {}).get("const") != type_:
            continue
        then = rule.get("then", {}).get("properties", {}).get("data")
        if then:
            check_schema(data, then, schema, "data")


def active_flow(task):
    """The task's flow when it belongs to the current attempt and the task is open, else None."""
    flow = task.get("flow")
    if isinstance(flow, dict) and flow.get("attempt") == task.get("attempt", 0) and task.get("stage") != "closed":
        return flow
    return None


def open_action(task, action_id):
    """The open action with this id, or None."""
    actions = (active_flow(task) or {}).get("open")
    if not isinstance(actions, list):
        return None
    return next((a for a in actions if isinstance(a, dict) and a.get("id") == action_id), None)


def waiting_for(task, action_id):
    """True when the active flow waits for the developer's answer to this action."""
    flow = active_flow(task) or {}
    continuation = flow.get("continuation")
    return flow.get("step") == "waiting" and isinstance(continuation, dict) and continuation.get("id") == action_id


def has_open_need(needs, n):
    """True when a need of task `n` has no answer yet."""
    return any(isinstance(x, dict) and str(x.get("task")) == str(n) and "answer" not in x for x in needs or [])


def pause_refusal(task, needs=None, n=None):
    """The reason why the task is not Running, or "" when it is. `needs` (the state's list) and `n` add the
    check for an unanswered need of the task."""
    stage = task.get("stage")
    if stage in NO_LEGACY_STAGES:
        return f"task is {stage}"
    flow = active_flow(task)
    if flow is None:
        return "the task has no active flow"
    if flow.get("paused"):
        return "the task is already paused"
    if flow.get("step") in ENDED_STEPS or flow.get("step") == "waiting":
        return f"the flow is {flow.get('step')}"
    if n is not None and has_open_need(needs, n):
        return "the task waits for a response"
    return ""


def one_line(text):
    return " ".join(CONTROL_RE.sub(" ", str(text)).split())[:MAX_TEXT]


def stop_note(events, n, flow):
    """`<reason>: <what the event that stopped the flow says>`; later events of the attempt are refused ones."""
    stop = next((e.get("event") for e in reversed(events)
                 if e.get("type") == "decision" and e.get("task") == n and e.get("attempt") == flow.get("attempt")
                 and e.get("reason") and not e.get("refused")), None)
    data = next((e.get("data", {}) for e in events if e.get("id") == stop), {})
    rejected = data.get("rejected") or ""
    text = data.get("text") or (rejected if rejected.startswith("cannot start the action runner") else
                                f"result refused: {rejected}" if rejected else "")
    if not text:
        paths = ((key, data.get(key)) for key in ("left", "out_of_plan"))
        text = "; ".join(f"{key.replace('_', ' ')} {', '.join(map(str, v)) if isinstance(v, list) else v}"
                         for key, v in paths if v)
    return one_line(": ".join(str(part) for part in (flow.get("reason"), text) if part))


def final_rows(state, events):
    """One row per flow that has ended or start that was refused, for the orchestrator (handled ones included)."""
    rows = []
    for n, task in state.get("tasks", {}).items():
        # a coordinator feature closes the rows of a merged or released task by itself (nothing is written)
        closed = state.get("engine") == "coordinator" and task.get("stage") in ("merged", "released")
        new = "handled" if closed else "new"
        run = task.get("run")
        refused = task.get("stage") == "todo" and task.get("runner") != "model" and isinstance(run, dict) \
            and run.get("refused") and type(run.get("attempt")) is int \
            and run["attempt"] > (task.get("attempt") or 0)  # as open_claim: an older refusal is not current
        if refused:
            stamp = re.sub(r"[^0-9]", "", str(run.get("started") or ""))  # each claim has its own stamp
            rows.append({"id": f"start-{n}-{run.get('attempt')}-{stamp}", "task": n, "attempt": run.get("attempt"),
                         "type": "refused", "data": {"pr": task.get("pr"), "text": run["refused"]}, "status": new})
            continue
        flow = active_flow(task)
        if flow is None or flow.get("step") not in ENDED_STEPS or flow.get("paused"):
            continue
        data = {"pr": flow.get("pr") or task.get("pr"), "text": stop_note(events, n, flow) or flow["step"]}
        rows.append({"id": f"flow-{n}-{flow.get('attempt')}", "task": n, "attempt": flow.get("attempt"),
                     "type": flow["step"], "data": data, "status": new})
    return rows


def action_event_id(n, attempt, action, slot="result"):
    """The only event id an action's slot accepts."""
    digest = hashlib.sha256(json.dumps([n, attempt, action, slot]).encode()).hexdigest()
    return f"t{n}-a{attempt}-{digest[:16]}"


def payload_key(event):
    """What makes two events with one id the same delivery."""
    return json.dumps([event.get(k) for k in ("feature", "task", "attempt", "type", "data")], sort_keys=True)


def read_events(fdir):
    """The logged events in file order; a line that is not a JSON object is skipped with a warning."""
    try:
        raw = (fdir / "events.jsonl").read_bytes()
    except FileNotFoundError:
        return []
    events = []
    # split on \n only: the text may hold other Unicode line separators
    for num, line in enumerate(raw.decode(errors="replace").split("\n"), 1):
        if not line.strip():
            continue
        try:
            e = json.loads(line)
        except (ValueError, RecursionError):
            e = None
        if isinstance(e, dict):
            events.append(e)
        else:
            print(f"flowy-state: events.jsonl line {num} skipped: not a JSON object", file=sys.stderr)
    return events


WORK_EVENTS = ("tests-written", "implemented", "generated", "fixed", "pr-fixed", "committed")


def _name(e):
    return e.get("type") if isinstance(e, dict) else None


def _of(e, n):
    return isinstance(e, dict) and str(e.get("task")) == str(n)


def has_shipped(events, n):
    """True when task n has a `shipped` event."""
    return any(_of(e, n) and _name(e) == "shipped" for e in events)


def shipped_continuable(events, n):
    """True when task n has a `shipped` event and no work event of task n after the last one."""
    last = None
    for i, e in enumerate(events):
        if _of(e, n) and _name(e) == "shipped":
            last = i
    if last is None:
        return False
    return not any(_of(e, n) and _name(e) in WORK_EVENTS for e in events[last + 1:])


def append(fdir, event, roots=None):
    """Add one line with a single write; the caller holds the state lock."""
    if roots is None:
        roots = flowy_paths.feature_roots(fdir, task=event.get("task"))
    event = dict(event)
    for k in ("data", "reason", "refused"):
        if k in event:
            event[k] = flowy_paths.port_strings(event[k], roots)
    line = (dumps(event) + "\n").encode()
    fd = os.open(fdir / "events.jsonl", os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            line = b"\n" + line
        if os.write(fd, line) != len(line):
            os.ftruncate(fd, size)
            raise EventError("event", "partly written", "free disk space and send it again")
    finally:
        os.close(fd)


def task_of(event, state):
    n = event.get("task")
    return state.get("tasks", {}).get(n) if isinstance(n, str) else None


def status_of(event, state, resolve_revision):
    """(status, reason): handled, stale (with the reason) or new."""
    task = task_of(event, state)
    if task is None:
        return "stale", "task is not registered"
    if event.get("id") in task.get("handled", []):
        return "handled", ""
    if event.get("attempt") != task.get("attempt", 0):
        return "stale", f"task is at attempt {task.get('attempt', 0)}"
    if event.get("type") == "done":
        head = resolve_revision(task.get("branch"))
        if head is None:
            return "stale", "the task branch cannot be resolved"
        data = event.get("data")
        if not isinstance(data, dict) or head != data.get("revision"):
            return "stale", "the task branch is at another revision"
    return "new", ""


def legacy_rows(fdir, state, events):
    """Rows for the .run files of unfinished tasks that never sent an event (handled ones included)."""
    seen = [e.get("task") for e in events]
    rows = []
    for n, task in state.get("tasks", {}).items():
        if task.get("stage") in NO_LEGACY_STAGES or n in seen:
            continue
        for name in LEGACY_FILES:
            try:
                raw = (fdir / "tasks" / n / ".run" / name).read_bytes()
            except OSError:
                continue
            if not raw:
                continue
            text = raw.decode(errors="replace").split("\n", 1)[0].rstrip("\r")[:MAX_TEXT]
            rows.append({"id": f"legacy-t{n}-{hashlib.sha256(raw).hexdigest()[:12]}", "task": n,
                         "attempt": "legacy", "type": "legacy", "status": "legacy",
                         "data": {"file": name, "text": text}})
    return rows
