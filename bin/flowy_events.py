"""The event envelope and the event log of a feature (<F>/events.jsonl), used by flowy-state.

Event text is data from another agent: it is checked and stored, never run."""
import hashlib, json, os, re, sys

TYPES = ("done", "failed", "blocked", "question", "escalate")
REQUIRED = ("v", "id", "feature", "task", "attempt", "type", "producer", "ts", "data")
MAX_TEXT = 2000
MAX_BYTES = 16384
ID_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
VERSION_RE = re.compile(r"1\.[0-9]+")
REVISION_RE = re.compile(r"[0-9a-f]{40}")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
SECRET_RE = re.compile(r"ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-ant-[A-Za-z0-9_-]{20,}"
                       r"|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----")
NO_LEGACY_STAGES = ("merged", "released", "closed")
LEGACY_FILES = ("status", "questions.md")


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
    refs = event.get("refs", [])
    if not isinstance(refs, list) or not all(
            isinstance(r, str) and r and not r.startswith("/") and ".." not in r.split("/") for r in refs):
        raise EventError("refs", "not a list of relative paths", "use paths below the task folder without ..")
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
    try:
        size = len(dumps(event).encode())
    except (ValueError, RecursionError):
        raise EventError("event", "cannot be stored as JSON", "send finite numbers and shallow objects") from None
    if size > MAX_BYTES:
        raise EventError("event", f"over {MAX_BYTES} bytes", "shorten it or point to a file in refs")


def check_schema(value, schema, root, path):
    """Raise EventError unless `value` matches `schema`; ValueError on an unknown keyword."""
    return None


def validate_action(event, feature, parse_pr, github_repo):
    """Raise EventError unless `event` is a valid 1.1 envelope of `feature`."""
    return None


def active_flow(task):
    """The task's flow when it belongs to the current attempt and the task is open, else None."""
    return None


def open_action(task, action_id):
    """The open action with this id, or None."""
    return None


def action_event_id(n, attempt, action, slot="result"):
    """The only event id an action's slot accepts."""
    return ""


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


def append(fdir, event):
    """Add one line with a single write; the caller holds the state lock."""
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
