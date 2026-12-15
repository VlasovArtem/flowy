"""The RED verdict (ADR 0006): planned tests, test events, and the verdict over them. Pure functions, no process, no state."""
import json
import re

import flowy_scope

BUILD = "build"
ERROR = "error"
REGRESS = "regress"
PASSES = "passes"
MISSING = "missing"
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


def _real_panic(text):
    """True for a panic or fatal error that is not the `not implemented` stub."""
    return any("not implemented" not in m.group(1) for m in _PANIC.finditer(text))


def _aggregate(events):
    """tests: (package, test) -> record; pkg_text: package (or None) -> package-level text; build lines."""
    tests, pkg_text, build, build_text = {}, {}, False, []
    for e in events.events:
        pkg = e.get("Package") or e.get("ImportPath") or ""
        action, test, output = e.get("Action"), e.get("Test"), e.get("Output", "")
        if action == "build-fail":
            build = True
        elif action == "build-output":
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
    """(result_line, details): details is a list of lines, one violation each."""
    tests, pkg_text, other, build, build_text = _aggregate(events)
    violations = []  # (kind, name)
    aborted = set()  # packages whose panic is a real error

    matched = {}  # (pkg, test) -> planned name
    per_planned = {p: [] for p in planned}
    for key in tests:
        for p in planned:
            if matches(p, *key):
                matched.setdefault(key, p)
                per_planned[p].append(key)

    # a panic with no test of its own: package-level text, or plain lines
    unattributed = {}  # planned name or full id -> kind
    for pkg, text in list(pkg_text.items()) + [(None, other)]:
        if not _real_panic(text):
            continue
        pkgs = [pkg] if pkg is not None else sorted({k[0] for k in tests} | set(pkg_text))
        for scope in pkgs:
            aborted.add(scope)
            started = [k for k, t in tests.items() if k[0] == scope and t["started"] and t["action"] is None]
            for key in started:
                if key in matched:
                    unattributed[matched[key]] = ERROR
                else:
                    unattributed.setdefault(f"{key[0]}.{key[1]}", REGRESS)
            if not started:
                first = next((p for p in planned if _in_package(p, scope)), None)
                if first:
                    unattributed[first] = ERROR

    failing = False
    for p in planned:
        keys = per_planned[p]
        recs = [tests[k] for k in keys]
        is_error = unattributed.get(p) == ERROR
        for k, t in zip(keys, recs):
            if t["action"] in ("fail", None) and (_real_panic(t["output"]) or t["kind"] == "error"):
                is_error = True
                aborted.add(k[0])
        if is_error:
            violations.append((ERROR, p))
            failing = True
        elif any(t["action"] == "fail" for t in recs):
            failing = True
        elif any(t["action"] == "pass" for t in recs):
            violations.append((PASSES, p))
        else:
            violations.append((MISSING, p))

    failed_planned = {k for p in planned for k in per_planned[p] if tests[k]["action"] == "fail"}
    for key, t in tests.items():
        if key in matched or t["action"] != "fail":
            failing = failing or t["action"] == "fail"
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
        return f"RED-UNJUDGED exit {exit_code} without a failing test", []

    details = [f"{BUILD}: {line.strip()}" for line in build_text] if build else []
    if build:
        violations.insert(0, (BUILD, ""))
    order = sorted(violations, key=lambda v: PRECEDENCE.index(v[0]))
    details += [f"{kind} {name}" for kind, name in order if kind != BUILD]
    if any(kind == MISSING and any(_in_package(name, pk) for pk in aborted) for kind, name in violations):
        details.append(ABORTED)
    if not order:
        return "RED-OK", details
    kind, name = order[0]
    return f"RED-INVALID {kind} {name}".rstrip(), details
