"""The RED verdict (ADR 0006): planned tests, test events, and the verdict over them. Pure functions, no process, no state."""
import hashlib
import json
import math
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
ADOPTED = "RED-ADOPTED"
UNJUDGED_ROW = "unjudged"
FAIL = "fail"
PRECEDENCE = (BUILD, ERROR, REGRESS, PASSES, MISSING)
SLOW_TEST = 2.0
SLOW_TOTAL = 10.0
DURATION_PREFIXES = ("duration ", "WARN slow ")

ABORTED = "package aborted by panic; stubs should return errors"
_BUILD_MARKERS = ("[build failed]", "[setup failed]")
_PANIC = re.compile(r"(?m)^\s*(?:panic:|fatal error:)(.*)$")


class Unreadable(Exception):
    """The test output holds no test events."""


class Events:
    """Parsed test output: `events` (JSON objects with an Action) and `text` (the other lines)."""

    def __init__(self, events=None, text=None, rust=False):
        self.events = events or []
        self.text = text or []
        self.rust = rust  # parsed from plain cargo output: bare planned names are Rust test names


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


def _split_cells(line):
    """Cells of one table line; an escaped pipe (\\|) is cell content, so later columns keep their place."""
    return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def kept_tests(plan_text):
    """Names of the "Tests first" rows whose Action is `keep`: they pass before the code and must still pass.

    A name that another row plans with a different Action is not kept."""
    lines = [l for l in flowy_scope.section(plan_text, "Tests first").splitlines() if l.strip().startswith("|")]
    if not lines:
        return set()
    header = [c.replace("`", "").strip().lower() for c in _split_cells(lines[0])]
    if "action" not in header:
        return set()
    column, keep, other = header.index("action"), set(), set()
    for line in lines[1:]:
        cells = _split_cells(line)
        if len(cells) < 3:
            continue
        name = cells[2].replace("`", "").strip().replace(" ", "_")
        action = cells[column].replace("`", "").strip().lower() if len(cells) > column else ""
        (keep if re.match(r"keep\b", action) else other).add(name)
    return keep - other


def _shared(a, b):
    """How many leading characters two names share."""
    return next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))


def plan_rows(plan_text, approved=()):
    """({"unit": names, "integration": names}, keep): the planned tests, and those of them that must pass.

    approved: tests whose change was allowed after the plan was written (ADR 0058). They must fail first like a
    `change` row; one the plan does not list joins the kind of the planned row with the longest common name."""
    own = {k: planned_tests(plan_text, k) for k in ("unit", "integration")}
    keep = kept_tests(plan_text) - set(approved)
    listed = [(n, k) for k in ("unit", "integration") for n in own[k]]
    for name in dict.fromkeys(approved):
        if any(name == n for n, _ in listed):
            continue
        kind = max(listed, key=lambda row: _shared(name, row[0]), default=("", "unit"))[1]
        own[kind].append(name)
    return own, keep


def parse_events(text):
    events, other = [], []
    in_section = False  # captured cargo test stdout: never a Go event
    for line in text.splitlines():
        if in_section:
            if _cargo_section_end(line):
                in_section = False
            else:
                if line.strip():
                    other.append(line)
                continue
        if _CARGO_SECTION.match(line):
            in_section = True
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            obj = None
        if isinstance(obj, dict) and "Action" in obj:
            events.append(obj)
        elif line.strip():
            other.append(line)
    if not events:
        cargo = _parse_cargo(text)
        if cargo is None:
            raise Unreadable("no test events")
        return cargo
    return Events(events, other)


_CARGO_HEADER = re.compile(r"^\s*Running (?:.*\()?(?:\S*/)?deps/([^/\s)]+?)-[0-9a-f]+\)?\s*$")
_CARGO_DOC = re.compile(r"^\s*Doc-tests (\S+)")
_CARGO_TEST = re.compile(r"^test (.+?)(?: - should panic)? \.\.\. (ok|FAILED|ignored)(?:,.*)?$")
_CARGO_SECTION = re.compile(r"^---- (.+?) stdout ----$")
_CARGO_RANK = {"fail": 2, "pass": 1, "skip": 0}
_CARGO_ACTION = {"ok": "pass", "FAILED": "fail", "ignored": "skip"}
_RUST_PATH = re.compile(r"[A-Za-z_]\w*(?:::[A-Za-z_]\w*)+")


def _cargo_section_end(line):
    return line.startswith("---- ") or line.strip() == "failures:" or line.startswith("test result:")


def _parse_cargo(text):
    """Plain `cargo test` output as Go-shaped events, or None when it holds no known cargo marker."""
    events, other, pending = [], [], []
    outcomes = {}  # (crate, path) -> merged action: any fail, else any pass, else skip
    crate, section, known, build = "", None, False, False
    for line in text.splitlines():
        stripped = line.strip()
        if section is not None:
            if _cargo_section_end(line):
                section = None
            else:
                if stripped:
                    events.append({"Action": "output", "Package": crate, "Test": section, "Output": f"> {line}\n"})
                continue
        header = _CARGO_HEADER.match(line) or _CARGO_DOC.match(line)
        if header:
            crate, known = header.group(1), True
            events.append({"Action": "start", "Package": crate})
            continue
        m = _CARGO_SECTION.match(line)
        if m:
            section = m.group(1)
            continue
        m = _CARGO_TEST.match(line)
        if m:
            known = True
            key, action = (crate, m.group(1)), _CARGO_ACTION[m.group(2)]
            if key not in outcomes or _CARGO_RANK[action] > _CARGO_RANK[outcomes[key]]:
                outcomes[key] = action
            continue
        if "fatal runtime error" in line or "SIGSEGV" in line:
            events.append({"Action": "output", "Package": crate, "Output": f"panic: {stripped}\n"})
            other.append(line)
            continue
        if "could not compile" in line:
            build, known = True, True
            events.append({"Action": "build-fail", "Package": crate, "Output": "\n".join(pending + [line])})
            pending = []
            continue
        if stripped.startswith(("error[", "error:")):
            pending.append(line)
        elif stripped:
            other.append(line)
    if not known and not build:
        return None
    if not build:
        other.extend(pending)
    for (pkg, path), action in outcomes.items():
        events.append({"Action": "run", "Package": pkg, "Test": path})
        events.append({"Action": action, "Package": pkg, "Test": path})
    return Events(events, other, rust=True)


def _rust_shaped(planned):
    return bool(_RUST_PATH.fullmatch(planned))


def matches(planned, package, test):
    """A planned name matches when it equals package.test or ends it right after a `.` or `/`;
    a Rust path (`a::b::c`) matches crate::test or ends it right after `::`."""
    if _rust_shaped(planned):
        full = f"{package.replace('-', '_')}::{test}"
        return full == planned or full.endswith("::" + planned)
    full = f"{package}.{test}"
    if full == planned:
        return True
    return full.endswith(planned) and full[-len(planned) - 1] in "./"


def _in_package(planned, package):
    if _rust_shaped(planned):
        return planned.split("::")[0] == package.replace("-", "_")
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


def _depth(planned, package, test):
    """How many `/` parts of the test the planned name covers, 0 when it does not cover it."""
    parts = test.split("/")
    return next((i for i in range(1, len(parts) + 1) if matches(planned, package, "/".join(parts[:i]))), 0)


def _own_keys(planned, keys, tests, must):
    """The keys a kept test answers for: not a subtest that a row in `must` names, nor a parent that failed with it."""
    def named(key):
        return any(_depth(q, *key) > _depth(planned, *key) for q in must)

    def failed_below(key):
        return any(k[0] == key[0] and k[1].startswith(key[1] + "/") and tests[k]["action"] == "fail" and named(k)
                   for k in keys)

    def failed_itself(key):
        return any(k[0] == key[0] and k[1].startswith(key[1] + "/") and tests[k]["action"] == "fail" and not named(k)
                   for k in keys)

    return [k for k in keys if not named(k) and (not failed_below(k) or failed_itself(k))]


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


def verdict(planned, events, exit_code, packages_given=True, adopted=(), ignore=(), kinds=None, keep=()):
    """(result_line, details). details: the build lines prefixed 'build: ', then one violation per line,
    then the abort note when it applies, then one `row <kind> <name> <reason>` line per row that is not a
    correct failure; [] for the exit UNJUDGED. packages_given is not used here.
    adopted: planned names of kinds without a json command, never `missing` but `unjudged` when not reported.
    ignore: planned names of another json kind: their test events are neither judged nor `regress`,
    but their failures still count as a failing test of the run (the nonzero exit is explained).
    keep: planned names that must pass instead of fail; a kept test that fails is `regress`."""
    tests, pkg_text, other, build, build_text = _aggregate(events)
    adopted = set(adopted)
    kinds = kinds or {}
    ignore = [n for n in ignore if n not in planned]
    unjudged_rows = []
    violations = []  # (kind, name)
    aborted = set()  # packages whose panic is a real error

    matched = {}  # (pkg, test) -> planned name
    per_planned = {p: [] for p in planned}
    for key in tests:
        for p in planned:
            if _belongs(p, *key):
                matched.setdefault(key, p)
                per_planned[p].append(key)
        if key not in matched and any(_belongs(n, *key) for n in ignore):
            matched[key] = next(n for n in ignore if _belongs(n, *key))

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
                here = [p for p in planned if _in_package(p, scope)]
                if not here:
                    here = [p for p in planned if _rust_shaped(p) or events.rust][:1]
                for p in (here if adopted else here[:1]):  # a shared run errors every row in the package
                    mark(p, ERROR)

    # a test of its own that started, never ended and panicked
    for key, t in tests.items():
        if key not in matched and t["started"] and t["action"] is None and _any_panic(t["output"]):
            aborted.add(key[0])
            mark(f"{key[0]}.{key[1]}", REGRESS)

    failing = False
    must = [p for p in planned if p not in keep]
    for p in planned:
        keys = per_planned[p]
        reported = bool(keys)
        if p in keep:
            keys = _own_keys(p, keys, tests, must)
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
        elif p in keep and (unattributed.get(p) == FAIL or any(t["action"] == "fail" for t in recs)):
            violations.append((REGRESS, p))
            failing = True
        elif p in keep and (any(t["action"] == "pass" for t in recs) or (reported and not keys)):
            continue
        elif unattributed.get(p) == FAIL or any(t["action"] == "fail" for t in recs):
            failing = True
        elif any(t["action"] == "pass" for t in recs):
            violations.append((PASSES, p))
        elif p in adopted and not build and not any(_in_package(p, pk) for pk in aborted):
            unjudged_rows.append(p)
        else:
            violations.append((MISSING, p))

    failed_planned = {k for p in planned for k in per_planned[p] if tests[k]["action"] == "fail"}
    for key, t in tests.items():
        if t["action"] != "fail":
            continue
        failing = True
        if key in matched:
            continue
        if any(k[0] == key[0] and k[1].startswith(key[1] + "/") for k in failed_planned):
            continue
        violations.append((REGRESS, f"{key[0]}.{key[1]}"))
    for name, kind in unattributed.items():
        if kind == REGRESS:
            violations.append((REGRESS, name))
            failing = True

    if any(unattributed.get(n) in (ERROR, FAIL) for n in ignore):
        failing = True
    if exit_code != 0 and not failing and not build:
        return f"{UNJUDGED} exit {exit_code} without a failing test", []

    details = [f"{BUILD}: {line.strip()}" for line in build_text] if build else []
    if build:
        violations.insert(0, (BUILD, ""))
        rows = [(kinds.get(p, "unit"), p, BUILD) for p in planned]
    else:
        rows = [(kinds.get(name, "unit"), name, kind) for kind, name in violations]
        rows += [(kinds.get(name, "unit"), name, UNJUDGED_ROW) for name in unjudged_rows]
    order = sorted(violations, key=lambda v: PRECEDENCE.index(v[0]))
    details += [f"{kind} {name}" for kind, name in order if kind != BUILD]
    if any(kind == MISSING and any(_in_package(name, pk) or (events.rust and not _rust_shaped(name) and "." not in name) for pk in aborted) for kind, name in violations):
        details.append(ABORTED)
    details += [f"row {k} {n} {r}" for k, n, r in rows]
    if not order:
        if unjudged_rows:
            names = ", ".join(sorted({kinds.get(n, "unit") for n in unjudged_rows}))
            return f"{UNJUDGED} adopted rows not reported ({names}): {' '.join(unjudged_rows)}", details
        return OK, details
    kind, name = order[0]
    return f"{INVALID} {kind} {name}".rstrip(), details


_VOLATILE = ((re.compile(r"/\S+"), "<path>"),
             (re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d\S*"), "<time>"),
             (re.compile(r"\d+(?:\.\d+)?(?:ms|s)\b"), "<time>"),
             (re.compile(r"\d+"), "<n>"))


def signature(rows, build_text=""):
    """16 hex chars naming a red failure: for a build, the build output without paths, times and numbers;
    otherwise the sorted (kind, name, reason) rows."""
    rows = [tuple(r) for r in rows]
    if any(r[2] == BUILD for r in rows):
        text = build_text
        for pattern, repl in _VOLATILE:
            text = pattern.sub(repl, text)
        basis = "build\n" + "\n".join(l.strip() for l in text.splitlines() if l.strip())
    else:
        basis = "\n".join(sorted("|".join(r) for r in rows))
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def _elapsed(events):
    """(package, test) -> the largest numeric Elapsed on a final pass/fail/skip event."""
    times = {}
    for e in events.events:
        value = e.get("Elapsed")
        if e.get("Action") not in ("pass", "fail", "skip") or not e.get("Test"):
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        try:
            seconds = float(value)
        except OverflowError:
            continue
        if not math.isfinite(seconds) or seconds < 0:
            continue
        key = (e.get("Package") or e.get("ImportPath") or "", e["Test"])
        times[key] = max(times.get(key, 0.0), seconds)
    return times


def duration_lines(planned, events):
    """Report lines for the planned tests: the total, a WARN per slow test and for a slow total, or
    `duration unavailable` when no planned test has a time. Report only: the verdict never reads them."""
    times = _elapsed(events)
    per_test = []
    for p in planned:
        exact = [(k, t) for k, t in times.items() if matches(p, *k)]
        found = exact or [(k, t) for k, t in times.items() if _belongs(p, *k)]
        if found:
            per_test.append((p, max(t for _, t in found), {k for k, _ in found}))
    if not per_test:
        return ["duration unavailable"]

    def covered(keys, own):
        # an inclusive parent already holds the time of its descendants: count them once
        return all(any(o is not own and a[0] == k[0] and k[1].startswith(a[1] + "/")
                       for o in per_test for a in o[2]) for k in keys)

    total = sum(t for _, t, keys in per_test if not covered(keys, next(o for o in per_test if o[2] is keys)))
    lines = [f"duration {total:.1f}s total, {len(per_test)} tests"]
    lines += [f"WARN slow test {p} {t:.1f}s (over {SLOW_TEST:g}s)" for p, t, _ in per_test if t > SLOW_TEST]
    if total > SLOW_TOTAL:
        lines.append(f"WARN slow total {total:.1f}s (over {SLOW_TOTAL:g}s)")
    return lines
