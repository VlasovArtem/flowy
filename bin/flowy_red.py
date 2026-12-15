"""The RED verdict (ADR 0006): planned tests, test events, and the verdict over them. Pure functions, no process, no state."""
import json
import re

import flowy_scope

BUILD = "build"
ERROR = "error"
REGRESS = "regress"
PASSES = "passes"
MISSING = "missing"
OK = "RED-OK"
INVALID = "RED-INVALID"
UNJUDGED = "RED-UNJUDGED"
FAIL = "fail"
PRECEDENCE = (BUILD, ERROR, REGRESS, PASSES, MISSING)

ABORTED = "package aborted by panic; stubs should return errors"
_BUILD_MARKERS = ("[build failed]", "[setup failed]")
_PANIC = re.compile(r"(?m)^\s*(?:panic:|fatal error:)(.*)$")


class Unreadable(Exception):
    """The test output holds no test events."""


class Events:
    """Parsed test output: `events` (JSON objects with an Action) and `text` (the other lines)."""

    def __init__(self, events=None, text=None):
        self.events = events or []
        self.text = text or []


def planned_tests(plan_text, kind):
    """Names of the rows of the plan's "Tests first" table of the given kind (`unit` or `integration`)."""
    names = []
    for cells in flowy_scope.table(flowy_scope.section(plan_text, "Tests first")):
        if len(cells) < 3:
            continue
        name = cells[2].replace("`", "").strip().replace(" ", "_")
        row_kind = "integration" if len(cells) > 3 and "integration" in cells[3].lower() else "unit"
        if name and row_kind == kind:
            names.append(name)
    return names


def parse_events(text):
    events, other = [], []
    for line in text.splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            obj = None
        if isinstance(obj, dict) and "Action" in obj:
            events.append(obj)
        elif line.strip():
            other.append(line)
    if not events:
        raise Unreadable("no test events")
    return Events(events, other)


def matches(planned, package, test):
    """A planned name matches when it equals package.test or ends it right after a `.` or `/`."""
    full = f"{package}.{test}"
    if full == planned:
        return True
    return full.endswith(planned) and full[-len(planned) - 1] in "./"


def _in_package(planned, package):
    for i, ch in enumerate(planned):
        if ch == "." and i:
            prefix = planned[:i]
            if package == prefix or package.endswith("/" + prefix) or package.endswith("." + prefix):
                return True
    return False


def _belongs(planned, package, test):
    """True when the test is the planned one or a subtest below it."""
    parts = test.split("/")
    return any(matches(planned, package, "/".join(parts[:i])) for i in range(len(parts), 0, -1))


def _any_panic(text):
    """True for any panic or fatal error, the `not implemented` stub included."""
    return bool(_PANIC.search(text))


def _real_panic(text):
    """True for a panic or fatal error that is not the `not implemented` stub."""
    return any("not implemented" not in m.group(1) for m in _PANIC.finditer(text))


def _aggregate(events):
    """Returns (tests, pkg_text, other, build, build_text).

    tests: (package, test) -> record; pkg_text: package -> package-level text ('' key when the event has
    no package); other: the non-JSON lines joined; build: bool; build_text: the build output lines."""
    tests, pkg_text, build, build_text = {}, {}, False, []
    for e in events.events:
        pkg = e.get("Package") or e.get("ImportPath") or ""
        action, test, output = e.get("Action"), e.get("Test"), e.get("Output", "")
        if action == "build-fail":
            build = True
        if action in ("build-fail", "build-output"):
            build_text.extend(l for l in output.splitlines() if l.strip())
        if test:
            t = tests.setdefault((pkg, test), {"action": None, "output": "", "started": False, "kind": None})
            t["output"] += output
            if action in ("run", "start"):
                t["started"] = True
            elif action in ("pass", "fail", "skip"):
                t["action"] = action
                t["kind"] = e.get("FailureKind", t["kind"])
        else:
            if action == "output":
                pkg_text[pkg] = pkg_text.get(pkg, "") + output
            if action == "fail" and e.get("FailedBuild"):
                build = True
    for pkg, text in pkg_text.items():
        if any(m in text for m in _BUILD_MARKERS):
            build = True
            build_text.extend(l for l in text.splitlines() if any(m in l for m in _BUILD_MARKERS))
    other = "\n".join(events.text)
    if any(m in other for m in _BUILD_MARKERS):
        build = True
    if build:
        build_text.extend(l for l in events.text if l.strip())
    return tests, pkg_text, other, build, build_text


def verdict(planned, events, exit_code, packages_given=True):
    """(result_line, details). details: the build lines prefixed 'build: ', then one violation per line,
    then the abort note when it applies; [] for UNJUDGED. packages_given is not used here."""
    tests, pkg_text, other, build, build_text = _aggregate(events)
    violations = []  # (kind, name)
    aborted = set()  # packages whose panic is a real error

    matched = {}  # (pkg, test) -> planned name
    per_planned = {p: [] for p in planned}
    for key in tests:
        for p in planned:
            if _belongs(p, *key):
                matched.setdefault(key, p)
                per_planned[p].append(key)

    # a panic with no test of its own: package-level text, or plain lines
    unattributed = {}  # planned name or full id -> kind

    def mark(name, kind):
        if unattributed.get(name) != ERROR:
            unattributed[name] = kind

    for pkg, text in list(pkg_text.items()) + [(None, other)]:
        if not _any_panic(text):
            continue
        real = _real_panic(text)
        pkgs = [pkg] if pkg is not None else sorted({k[0] for k in tests} | set(pkg_text))
        for scope in pkgs:
            aborted.add(scope)
            started = [k for k, t in tests.items() if k[0] == scope and t["started"] and t["action"] is None]
            for key in started:
                if key in matched:
                    mark(matched[key], ERROR if real else FAIL)
                else:
                    mark(f"{key[0]}.{key[1]}", REGRESS)
            if not started and real:
                first = next((p for p in planned if _in_package(p, scope)), None)
                if first:
                    mark(first, ERROR)

    # a test of its own that started, never ended and panicked
    for key, t in tests.items():
        if key not in matched and t["started"] and t["action"] is None and _any_panic(t["output"]):
            aborted.add(key[0])
            mark(f"{key[0]}.{key[1]}", REGRESS)

    failing = False
    for p in planned:
        keys = per_planned[p]
        recs = [tests[k] for k in keys]
        is_error = unattributed.get(p) == ERROR
        for k, t in zip(keys, recs):
            if t["action"] not in ("fail", None):
                continue
            if _any_panic(t["output"]):
                aborted.add(k[0])
            if _real_panic(t["output"]) or t["kind"] == "error":
                is_error = True
        if is_error:
            violations.append((ERROR, p))
            failing = True
        elif unattributed.get(p) == FAIL or any(t["action"] == "fail" for t in recs):
            failing = True
        elif any(t["action"] == "pass" for t in recs):
            violations.append((PASSES, p))
        else:
            violations.append((MISSING, p))

    failed_planned = {k for p in planned for k in per_planned[p] if tests[k]["action"] == "fail"}
    for key, t in tests.items():
        if key in matched or t["action"] != "fail":
            continue
        failing = True
        if any(k[0] == key[0] and k[1].startswith(key[1] + "/") for k in failed_planned):
            continue
        violations.append((REGRESS, f"{key[0]}.{key[1]}"))
    for name, kind in unattributed.items():
        if kind == REGRESS:
            violations.append((REGRESS, name))
            failing = True

    if exit_code != 0 and not failing and not build:
        return f"{UNJUDGED} exit {exit_code} without a failing test", []

    details = [f"{BUILD}: {line.strip()}" for line in build_text] if build else []
    if build:
        violations.insert(0, (BUILD, ""))
    order = sorted(violations, key=lambda v: PRECEDENCE.index(v[0]))
    details += [f"{kind} {name}" for kind, name in order if kind != BUILD]
    if any(kind == MISSING and any(_in_package(name, pk) for pk in aborted) for kind, name in violations):
        details.append(ABORTED)
    if not order:
        return OK, details
    kind, name = order[0]
    return f"{INVALID} {kind} {name}".rstrip(), details
