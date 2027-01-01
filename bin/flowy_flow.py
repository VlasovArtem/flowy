"""ADR 0032. Pure transitions over decoded JSON; flowy-state stores and applies them.

Start with feature, task, attempt, step="start", open=[], count=0. Keep the
returned task (including counters and continuations) for the next event.
Config supplies timeout (seconds), max_actions, checks and reviewers (ordered
unique names); optional level defaults to standard. Event ids are unique per
feature. The caller owns envelope admission, persistence and action execution.
The second return value contains only the newly scheduled subset of open.
"""
import re
from copy import deepcopy

from flowy_events import MAX_TEXT


class _ActionLimit(Exception):
    """Abort the entire transition before publishing any partial batch."""



_MISSING_HINT = ('check "Tests first" rows: names are pkg.Class.test (Python), pkg.TestName (Go) or '
                 'crate::mod::test (Rust); an #[ignore] test is not run')


_PASSING_HINT = "use a test that fails on the old behaviour, or set red: none with red_reason in the task plan"


def _same_passing_reason(passing):
    """One line: up to 10 distinct names (encounter order), then `and N more`, then the hint."""
    names = list(dict.fromkeys(passing))
    shown = ", ".join(names[:10])
    if len(names) > 10:
        shown += f" and {len(names) - 10} more"
    return f"red reports the same passing tests again: {shown}; {_PASSING_HINT}"


def _same_missing_reason(missing, red_reason):
    """One line: names; log <path> (when red ran); naming hint. Fits MAX_TEXT, the log path stays whole."""
    found = re.search(r"(?:^|\s)log (\S+)", red_reason if isinstance(red_reason, str) else "")
    log = f"log {found.group(1)}" if found else ""
    head = "red reports the same missing tests again: "

    def build(count, name_len, hint):
        shown = ", ".join(name[:name_len] for name in missing[:count])
        if count < len(missing):
            shown += f" and {len(missing) - count} more"
        return "; ".join(part for part in (head + shown, log, hint) if part)

    for count in range(min(10, len(missing)), 0, -1):
        text = build(count, 150, _MISSING_HINT)
        if len(text) <= MAX_TEXT:
            return text
    over = len(build(1, 150, _MISSING_HINT)) - MAX_TEXT
    hint = _MISSING_HINT[:max(0, len(_MISSING_HINT) - over)]
    text = build(1, 150, hint)
    if len(text) > MAX_TEXT:
        text = build(1, max(1, 150 - (len(text) - MAX_TEXT)), "")
    return text


def _same_signature_reason(data):
    """One line: the first reason (cut to fit MAX_TEXT, no newline) and the hint."""
    hint = "; the tests or the plan must change, a rewrite gives the same result"
    reason = " ".join(str(data.get("reason", "")).split())
    head = "red reports the same failure again: "
    room = MAX_TEXT - len(head) - len(hint)
    if len(reason) > room:
        reason = reason[:max(0, room - 3)] + "..."
    return head + reason + hint


def _conflict_reason(t, reason):
    """While a conflict recovery runs, a stop names the conflict, the base branch and the PR (ADR 0080)."""
    conflict = t.get("conflict")
    if isinstance(conflict, dict):
        reason = f"merge conflict with {conflict.get('base')} (PR {conflict.get('pr')}): {reason}"
    return reason[:MAX_TEXT]


def _in_recovery(action):
    """The open action belongs to a conflict recovery (its merge or the fix of its conflicts)."""
    return action["kind"] == "merge-base" or (action["kind"] == "fix" and action.get("source") == "conflict")


def _text(value):
    return isinstance(value, str) and bool(value)


def _limit_reason(t, names, with_details):
    details = t.get("fail_details", {}) if with_details else {}
    parts = [f"{n}: {details[n]}" if details.get(n) else n for n in names]
    return ("validation limit: " + "; ".join(parts))[:MAX_TEXT]


def _require(condition):
    if not condition:
        raise ValueError("invalid task, event or config structure")


def _validate(task, event, config):
    for obj in (task, event, config):
        _require(isinstance(obj, dict))
    for obj in (task, event):
        _require(_text(obj["feature"]) and _text(obj["task"]))
        _require(type(obj["attempt"]) is int and obj["attempt"] >= 0)
    _require(_text(task["step"]) and isinstance(task["open"], list))
    _require(isinstance(task.get("reviewed", False), bool))
    for key in ("count", "round", "fixes", "merges"):
        n = task.get(key, 0)
        _require(type(n) is int and n >= 0)
    _require(all(_text(event[k]) for k in ("v", "type", "id", "action", "ts")))
    _require(isinstance(event["data"], dict) and isinstance(event["producer"], dict))
    for a in task["open"]:
        _require(_text(a["kind"]) and _text(a["id"]) and a["status"] in ("pending", "started"))
        if a["kind"] == "fix" and "issues" not in a:
            failed = a["failures"]
            _require(isinstance(failed, list) and failed and all(map(_text, failed)))
    for key in ("max_actions", "timeout"):
        _require(type(config[key]) is int and config[key] > 0)
    _require(config.get("max_fixes") is None or (type(config["max_fixes"]) is int and 1 <= config["max_fixes"] <= 10))
    for key in ("checks", "reviewers"):
        names = config[key]
        _require(isinstance(names, list) and names and all(map(_text, names)))
        _require(len(set(names)) == len(names))
    _require(config.get("level", "standard") in ("fast", "standard", "heavy"))
    _require(isinstance(config.get("visual", False), bool))
    _require(isinstance(config.get("ci", True), bool))


# action kind -> event types an agent or script may report for it (agent-exited: only the launcher)
RESULTS = {kind: types if kind == "decider" else types + ("question", "blocked", "step-failed")
           for kind, types in {
               "branch": ("branch-ready",),
               "tests": ("tests-written",),
               "red": ("red-ok", "red-invalid", "red-unjudged"),
               "commit-tests": ("committed",),
               "commit": ("committed",),
               "visual": ("visual-done", "visual-failed"),
               "implement": ("implemented",),
               "generate": ("generated",),
               "check": ("checks-passed", "checks-failed"),
               "gate": ("checks-passed", "checks-failed"),
               "fix": ("fixed",),
               "review": ("review-done",),
               "verify": ("verified",),
               "ship": ("shipped",),
               "merge-base": ("base-merged", "merge-conflicted"),
               "ci": ("ci-passed", "ci-failed", "ci-conflict"),
               "signoff": ("signed-off", "changes-requested"),
               "final": ("final-checked",),
               "decider": ("decided",),
               "pr-fix": ("pr-fixed",),
           }.items()}

VISUAL_OK_OPTIONS = ("Approve", "Request changes", "Accept as is")


def _named(condition, field, problem):
    if not condition:
        raise ValueError(f"{field}: {problem}")


def check(task, config):
    """Raise ValueError when the stored task or config is not a valid `decide` input."""
    _named(isinstance(config, dict), "config", "not an object")
    for key in ("max_actions", "timeout"):
        _named(type(config.get(key)) is int and config[key] > 0, f"config.{key}", "not a positive integer")
    for key in ("checks", "reviewers"):
        names = config.get(key)
        _named(isinstance(names, list) and names and all(map(_text, names)) and len(set(names)) == len(names),
               f"config.{key}", "not a list of unique names")
    _named(config.get("max_fixes") is None or (type(config["max_fixes"]) is int and 1 <= config["max_fixes"] <= 10),
           "config.max_fixes", "not an integer from 1 to 10")
    _named(config.get("level", "standard") in ("fast", "standard", "heavy"), "config.level",
           "not fast, standard or heavy")
    _named(isinstance(config.get("visual", False), bool), "config.visual", "not true or false")
    _named(isinstance(config.get("ci", True), bool), "config.ci", "not true or false")
    _named(isinstance(task, dict), "task", "not an object")
    _named(isinstance(task.get("visual", {}), dict), "task.visual", "not an object")
    _named(isinstance(task.get("retries", {}), dict), "task.retries", "not an object")
    _named(isinstance(task.get("continuation"), (dict, type(None))), "task.continuation", "not an object")
    for key in ("failures", "findings", "prior", "unresolved", "queued", "resolutions", "missing_tests", "passing_tests",
                "approved_tests"):
        _named(isinstance(task.get(key, []), list), f"task.{key}", "not a list")
    _named(isinstance(task.get("fail_sigs", {}), dict) and all(map(_text, task.get("fail_sigs", {}).values())),
           "task.fail_sigs", "not an object of non-empty strings")
    _named(isinstance(task.get("fail_details", {}), dict) and all(map(_text, task.get("fail_details", {}).values())),
           "task.fail_details", "not an object of non-empty strings")
    _named(isinstance(task.get("repeats", []), list) and all(map(_text, task.get("repeats", []))),
           "task.repeats", "not a list of strings")
    try:
        event = {"v": "1.1", "type": "claim-next", "id": "check", "action": "claim-next", "ts": "check",
                 "feature": task["feature"], "task": task["task"], "attempt": task["attempt"],
                 "data": {}, "producer": {}}
        _validate(task, event, config)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("invalid task, event or config structure") from exc


def decide(task, event, config):
    """Raise ValueError for malformed structures. Block unmatched transitions."""
    try:
        _validate(task, event, config)
        return _advance(deepcopy(task), deepcopy(event), config)
    except _ActionLimit:
        return dict(deepcopy(task), step="blocked", reason=_conflict_reason(task, "action limit"), open=[]), []
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("invalid task, event or config structure") from exc


def resume(flow, before, attempt, event_id, config):
    """ADR 0033: the stored flow as a new attempt; returns (task, actions).

    A stopped flow continues from `before`, the flow as it was before the decision that stopped it. Open
    actions get new ids; the ids in `continuation` and `queued` stay, because answers refer to them."""
    try:
        stopped = flow.get("step") in ("blocked", "failed")
        if stopped and not isinstance(before, dict):
            raise ValueError("the flow from before the stop is not stored")
        task = deepcopy(before if stopped else flow)
        if task.get("step") == "done":
            raise ValueError("the flow is done")
        if len(task["open"]) > config["max_actions"]:
            raise ValueError("more open actions than the action limit")
        opened = task["open"]
        if any(a["kind"] == "check" and a["name"] not in config["checks"] for a in opened):
            # a check the workspace no longer configures cannot run: recheck with the configured ones
            opened = [dict(kind="check", name=n, timeout=config["timeout"]) for n in config["checks"]]
            task["step"] = "check"
        actions = [dict({k: v for k, v in a.items() if k != "signoff_answer"},
                        timeout=a.get("timeout", config["timeout"]), id=f"{event_id}.{i}", status="pending")
                   for i, a in enumerate(opened)]
        task.pop("missing_tests", None)
        task.pop("passing_tests", None)
        task.pop("red_signature", None)
        if not (task.get("question") == "red-unjudged" and any(x["kind"] == "decider" for x in task["open"])):
            task.pop("last_unjudged", None)  # a pending red-unjudged decider keeps the rows it asks about
        task.pop("unjudged_invalid", None)
        task.pop("fail_sigs", None)
        _named(all(map(_text, task.pop("fail_details", {}).values())), "task.fail_details",
               "not an object of non-empty strings")
        task.pop("extra_checks", None)
        task.pop("repeats", None)
        task.pop("validation", None)
        task.update(attempt=attempt, open=actions, count=len(actions), fixes=0, round=0, retries={})
        if "merges" in task:
            task["merges"] = 0  # a new attempt gets its own conflict recoveries
        if isinstance(task.get("conflict"), dict) and any(_in_recovery(a) for a in opened):
            task["conflict"]["resumed"] = True  # the recovery it continues is charged to the new attempt's budget
        return task, deepcopy(actions)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("invalid task, event or config structure") from exc


GATE_CHECKS = frozenset({"lint", "build", "unit", "integration"})


def _advance(t, event, cfg):
    typ, data, aid = event["type"], event["data"], event["action"]
    step, pending = t["step"], t["open"]
    rounds = t.get("round", 0)
    review_limit = 3 if cfg.get("level") == "heavy" else 1
    fixes = t.get("fixes", 0)
    max_fixes = cfg.get("max_fixes") or 3

    def stop(reason="unexpected event", state="blocked"):
        t.update(step=state, reason=_conflict_reason(t, reason), open=[])
        return t, []

    def emit(*jobs):
        count = t.get("count", 0) + len(jobs)
        if count > cfg["max_actions"]:
            raise _ActionLimit
        actions = [dict(job, id=f"{event['id']}.{i}", status="pending", timeout=cfg["timeout"])
                   for i, job in enumerate(jobs)]
        combined = pending + actions
        kinds = {a["kind"] for a in combined}
        if len(combined) > 1 and not (kinds <= {"check", "decider"} or kinds <= {"review", "decider"}):
            return stop()
        if len({a["id"] for a in combined}) != len(combined):
            return stop()
        t.update(open=combined, step=actions[0]["kind"], count=count)
        return t, actions

    def one(kind, **params):
        return emit(dict(kind=kind, **params))

    def validate():
        return emit(*(dict(kind="check", name=n) for n in [*cfg["checks"], *t.get("extra_checks", [])]))

    def after_ci():
        return one("signoff" if (t.get("visual") or {}).get("screens") else "final")

    def after_commit():
        if t.get("reviewed") and not t.get("unresolved"):
            return one("ship")
        if rounds >= review_limit:
            return stop("review limit")
        t["round"] = rounds + 1
        delta = {"delta": True} if rounds else {}
        if t.get("prior"):
            delta["prior"] = t["prior"]
        return emit(*(dict(kind="review", name=n, **delta) for n in _review_names(t, cfg)))

    if event["v"] != "1.1" or any(t[k] != event[k] for k in ("feature", "task", "attempt")):
        return stop()
    if typ == "blocked" and data.get("cause") == "prepare":
        return stop(("PR round not prepared: " + " ".join(str(data.get("text", "")).split()))[:MAX_TEXT])
    if typ == "blocked" and data.get("cause") == "conflict":
        return stop(" ".join(str(data.get("text", "")).split()) or "merge failed")
    if data.get("cause") in ("metadata", "scope") or data.get("left") or data.get("out_of_plan"):
        return stop("developer required")
    if step == "start" and not pending and (typ, aid) == ("claim-next", "claim-next"):
        return one("branch")
    if step == "start" and not pending and (typ, aid) == ("pr-round", "pr-round"):
        only = data["only"]
        _require(type(data["round"]) is int and data["round"] > 0 and type(data["escalate"]) is bool)
        _require(isinstance(only, list) and all(map(_text, only)))
        return one("pr-fix", round=data["round"], only=only, escalate=data["escalate"])

    continuation = t.get("continuation")
    question = t.get("question")

    def approve(names):
        """ADR 0058: red treats these tests like `change` rows; kept by a resume as a new attempt."""
        if names:
            t["approved_tests"] = sorted({*t.get("approved_tests", []), *names})

    def resume(answer, signoff=False):
        _require(_text(answer))
        resumed = {k: v for k, v in continuation.items() if k != "signoff_answer"}
        resumed.update(signoff_answer=answer) if signoff else resumed.update(answer=answer)
        if t.get("queued"):
            item = t["queued"].pop(0)
            t.update(continuation=item.pop("action"), question=item["question"])
            result, actions = emit(resumed, dict(kind="decider", **item))
            if actions:
                result["step"] = "decider"
            return result, actions
        t.update(continuation=None, question=None)
        return emit(resumed)

    if typ == "answered":
        if step == "waiting" and continuation and aid == continuation["id"]:
            asked = t.pop("asked_tests", [])
            if question == "test-change" and re.match(r"\W*allow\b", data["answer"], re.I):
                approve(asked)
            return resume(data["answer"], signoff=question == "visual-ok")
        return stop()

    matches = [a for a in pending if a["id"] == aid]
    if len(matches) != 1 or step in ("blocked", "failed", "done"):
        return stop()
    action = matches[0]
    kind = action["kind"]
    sibling = (continuation and step in ("decider", "waiting")
               and kind in ("check", "review") and kind == continuation["kind"])
    if step != kind and not sibling:
        return stop()
    pending.remove(action)
    if typ == "agent-exited":
        if data.get("budget_cap"):
            return stop("budget cap reached", "failed")
        retries = t.setdefault("retries", {})
        if retries.get(kind):
            return stop("retry limit", "failed")
        retries[kind] = 1
        result, actions = emit(action)
        if actions and sibling:
            result["step"] = step
        return result, actions

    if (kind, typ) in (("red", "red-ok"), ("red", "red-unjudged")):
        t.pop("passing_tests", None)
        t.pop("red_signature", None)
    if (kind, typ) == ("red", "red-unjudged"):
        unjudged = data.get("unjudged")
        t["last_unjudged"] = sorted(unjudged if isinstance(unjudged, list) and unjudged else [data["text"]])
    if typ == "question" and data.get("kind") == "visual-ok":
        if kind != "signoff":
            return stop()
        if sibling or continuation:
            return stop("developer required")
        t.update(continuation=action, question="visual-ok", step="waiting")
        return t, []
    if typ == "question" and data.get("kind") == "scope":
        if sibling or continuation:
            return stop("developer required")
        t.update(continuation=action, question="question", step="waiting")
        return t, []
    if typ in ("question", "blocked", "step-failed") or (kind, typ) == ("red", "red-unjudged"):
        question = "test-change" if typ == "question" and data.get("kind") == "test-change" else typ
        named = {"tests": data["tests"]} if question == "test-change" and data.get("tests") else {}
        if sibling:
            t.setdefault("queued", []).append(dict(action=action, question=question, text=data["text"], **named))
            return t, []
        if continuation:
            return stop("developer required")
        t.update(continuation=action, question=question)
        return one("decider", question=question, text=data["text"], **named)

    if (kind, typ) == ("decider", "decided") and continuation:
        decision = data["decision"]
        if decision == "fail":
            return stop("decision failed", "failed")
        if decision == "ask":
            t["step"] = "waiting"
            if action.get("tests"):
                t["asked_tests"] = action["tests"]
            return t, []
        if question == "red-unjudged" and decision in ("valid", "invalid"):
            t.update(continuation=None, question=None)
            if decision == "valid":
                return one("commit-tests")
            rows = t.get("last_unjudged")
            seen = t.get("unjudged_invalid") or []
            if rows and seen and isinstance(seen[0], str):  # an older flat list
                seen = [seen]
            if rows and rows in seen:
                return stop("the decider marked the same unjudged red rows invalid again: "
                            + ", ".join(map(str, rows))[:1500])
            if rows:
                t["unjudged_invalid"] = seen + [rows]
            if "missing_tests" in t:
                t["missing_tests"] = []
            t.pop("passing_tests", None)
            return one("tests", reason=data["reason"])
        if question == "test-change" and decision in ("allow", "refuse"):
            if decision == "allow":
                approve(action.get("tests"))
            return resume(decision)
        if question in ("question", "blocked", "step-failed") and decision == "plan":
            return resume(data["answer"])
        if question == "question" and decision in ("allow", "refuse"):  # a plain question has no allow or refuse: ask
            t["step"] = "waiting"
            return t, []
        return stop("invalid decision")

    direct = {
        ("branch", "branch-ready"): "tests",
        ("tests", "tests-written"): "red",
        ("red", "red-ok"): "commit-tests",
        ("commit-tests", "committed"): "implement",
        ("implement", "implemented"): "generate",
    }
    pair = kind, typ
    if pair == ("ci", "ci-passed"):
        t.pop("conflict", None)
        return after_ci()
    if pair == ("ci", "ci-conflict"):
        t["reviewed"] = True
        t["conflict"] = {"base": data["base"], "pr": data["pr"]}
        if t.get("merges", 0) >= 2:
            return stop("conflict recovery limit (2)")
        t["merges"] = t.get("merges", 0) + 1
        return one("merge-base")
    if pair in (("merge-base", "base-merged"), ("merge-base", "merge-conflicted")):
        if isinstance(t.get("conflict"), dict) and t["conflict"].pop("resumed", False):
            t["merges"] = t.get("merges", 0) + 1
    if pair == ("merge-base", "base-merged"):
        return one("generate")
    if pair == ("merge-base", "merge-conflicted"):
        files = data["files"]
        _require(isinstance(files, list) and files and all(map(_text, files)))
        return one("fix", source="conflict", failures=["conflict"], files=files)
    if pair == ("signoff", "signed-off"):
        _require(_text(action.get("signoff_answer")))  # only the developer's answer to the wait starts a sign-off
        _require(data["answer"] in ("approve", "accept") and isinstance(data["note"], str))
        if data["answer"] == "accept":
            _require(_text(data["note"]))
        t["signoff"] = {"answer": data["answer"], "note": data["note"]}
        return one("final")
    if pair == ("signoff", "changes-requested"):
        _require(_text(action.get("signoff_answer")))
        _require(_text(data["note"]))
        t.pop("signoff", None)
        t.update(fixes=0, count=0)
        return one("fix", source="signoff", failures=["signoff"], note=data["note"])
    if pair in direct:
        return one(direct[pair])
    if pair == ("red", "red-invalid"):
        missing = data.get("missing", [])
        _require(isinstance(missing, list) and all(map(_text, missing)))
        if missing and set(missing) == set(t.get("missing_tests", [])):
            return stop(_same_missing_reason(missing, data.get("reason", "")))
        passing = data.get("passing", [])
        _require(isinstance(passing, list) and all(map(_text, passing)))
        if not missing and passing and set(passing) == set(t.get("passing_tests", [])):
            return stop(_same_passing_reason(passing))
        sig = data.get("signature")
        if isinstance(sig, str) and sig:
            if sig == t.get("red_signature"):
                return stop(_same_signature_reason(data))
            t["red_signature"] = sig
        else:
            t.pop("red_signature", None)
        if missing or "missing_tests" in t:
            t["missing_tests"] = missing
        if passing and not missing:
            t["passing_tests"] = passing
        else:
            t.pop("passing_tests", None)
        return one("tests", reason=data["reason"])
    if pair == ("generate", "generated"):
        return validate()
    if pair == ("pr-fix", "pr-fixed"):
        _require(type(data["changed"]) is bool)
        return one("generate" if data["changed"] else "final")

    if kind in ("check", "gate") and typ in ("checks-passed", "checks-failed"):
        failures = t.get("failures", [])
        if typ == "checks-failed":
            failed = data["failed"]
            _require(isinstance(failed, list) and failed and all(map(_text, failed)))
            generators = data.get("generators", [])
            _require(isinstance(generators, list) and all(map(_text, generators)))
            if generators and (kind != "gate" or not set(generators) <= set(failed)):
                return stop()
            extra = set(failed) - set(cfg["checks"]) - set(generators)
            if extra and (kind == "gate" or set(failed) <= set(t.get("extra_checks", []))) and extra <= GATE_CHECKS:
                # the gate also requires a check the frozen config lacks (the workspace gained it after the flow
                # started): run it from now on, so the fix is rechecked on it
                t["extra_checks"] = sorted({*t.get("extra_checks", []), *extra})
            elif extra:
                return stop()
            if kind == "check" and failed != [action["name"]]:
                return stop()
            if kind == "check":
                sig = data.get("sig")
                _require(sig is None or _text(sig))
                name = action["name"]
                sigs = t.get("fail_sigs", {})
                if sig and sigs.get(name) == sig:
                    t.setdefault("repeats", []).append(name)
                detail = data.get("detail")
                _require(detail is None or _text(detail))
                if detail:
                    t.setdefault("fail_details", {})[name] = detail
                else:
                    t.get("fail_details", {}).pop(name, None)
                if sig:
                    t.setdefault("fail_sigs", {})[name] = sig
                elif name in sigs:
                    del sigs[name]
            failures = list(dict.fromkeys(failures + failed))
            if pending or sibling:
                t["failures"] = failures
        elif kind == "check":
            t.get("fail_sigs", {}).pop(action["name"], None)
            t.get("fail_details", {}).pop(action["name"], None)
        if pending or sibling:
            return t, []
        if failures:
            if t.get("repeats"):
                name = t["repeats"][0]
                t["repeats"] = []
                sig = t["fail_sigs"][name]
                return stop(f"{name} fails the same after a fix: {sig}"[:MAX_TEXT])
            if fixes >= max_fixes:
                return stop(_limit_reason(t, failures, kind == "check"), "failed")
            t["fixes"] = fixes + 1
            if "failures" in t:
                t["failures"] = []
            if kind == "gate" and data.get("generators"):
                return one("fix", failures=failures, generators=data["generators"])
            return one("fix", failures=failures)
        if kind == "check":
            return one("gate")
        if data["result"] != "GATE-OK":
            return stop("missing GATE-OK")
        return one("commit")

    if pair == ("fix", "fixed"):
        unresolved = data["unresolved"]
        _require(isinstance(unresolved, list) and all(map(_text, unresolved)))
        if "issues" in action:
            minors = {f["id"] for f in action.get("minors", [])}  # optional for the fixer: never open
            remaining = _remaining(action["issues"], dict(data, unresolved=[i for i in unresolved if i not in minors]))
            if data.get("resolutions"):
                t.setdefault("resolutions", []).extend(data["resolutions"])
            if "unresolved" in t:
                t["unresolved"] = remaining
            if remaining and max(1, rounds) >= review_limit:
                return stop("review limit")
            if max(1, rounds) < review_limit:
                t["prior"] = _merge(t.get("prior", []) + action["issues"])
                t["unresolved"] = remaining
            return validate()
        if unresolved:
            return stop("unresolved fix")
        if action.get("source") == "conflict":
            return one("merge-base", conclude=True)
        if action.get("source") in ("ci", "visual", "signoff"):
            return validate()
        if action.get("generators"):
            return one("generate")
        return emit(*(dict(kind="check", name=n, targeted=True) for n in action["failures"]))

    if pair == ("commit", "committed"):
        return one("visual") if cfg.get("visual") else after_commit()

    if kind == "visual" and typ in ("visual-done", "visual-failed"):
        screens = data["screens"]
        _require(isinstance(screens, list))
        for s in screens:
            _require(isinstance(s, dict) and _text(s["name"]) and type(s["score"]) in (int, float))
            _require(s.get("max_score") is None or type(s["max_score"]) in (int, float))
        _require(type(data["round"]) is int and data["round"] >= 1)
        t["visual"] = {"round": data["round"], "screens": screens}
        if isinstance(data.get("report"), str) and data["report"]:  # compact event: the full rows are in this file
            t["visual"]["report"] = data["report"]
        if typ == "visual-done":
            return after_commit()
        if fixes >= max_fixes:
            reason = "visual limit: " + ", ".join(
                f"{s['name']} diff={s['score']:.3f} (max {s['max_score']:.3f})"
                for s in screens if s.get("max_score") is not None and s["score"] > s["max_score"])
            return stop(reason[:MAX_TEXT], "failed")
        t["fixes"] = fixes + 1
        return one("fix", source="visual", failures=["visual"])

    if pair == ("review", "review-done"):
        findings = t.get("findings", []) + data["findings"]
        if pending or sibling:
            t["findings"] = findings
            return t, []
        if "findings" in t:
            t["findings"] = []
        merged = _merge(t.get("unresolved", []) + findings)
        serious = [f for f in merged if f["severity"] in ("critical", "major")]
        if serious:
            minors = [f for f in merged if f["severity"] == "minor"]
            return one("verify", findings=serious, **({"minors": minors} if minors else {}))
        t["reviewed"] = True
        return one("ship")

    if pair == ("verify", "verified"):
        issues = _issues(action["findings"], data["verdicts"])
        if "unresolved" in t:
            t["unresolved"] = issues
        if not issues or rounds >= review_limit:
            t["reviewed"] = True
        if not issues:
            return one("ship")
        return one("fix", issues=issues, **({"minors": action["minors"]} if action.get("minors") else {}))
    if pair == ("ship", "shipped"):
        t["pr"] = data["pr"]
        return one("ci") if cfg.get("ci", True) else after_ci()
    if pair == ("ci", "ci-failed"):
        t["reviewed"] = True
        if fixes >= max_fixes:
            return stop(_limit_reason(t, ["ci"], False), "failed")
        t["fixes"] = fixes + 1
        return one("fix", source="ci", failures=["ci"])
    if pair == ("final", "final-checked"):
        if data["ok"] is not True:
            return stop("final checks failed")
        t["step"] = "done"
        return t, []
    return stop()


def _remaining(issues, data):
    """Require evidence before dropping disputed issues, even at the round cap."""
    pending = set(data["unresolved"])
    _require(pending <= {f["id"] for f in issues})
    for f in issues:
        if f.get("status") != "disputed":
            continue
        evidence = [r for r in data.get("resolutions", []) if r["id"] == f["id"]]
        if len(evidence) == 1:
            r = evidence[0]
            if _text(r.get("test")) and r.get("passed") is True:
                continue
            if f.get("protected") and re.fullmatch(r"[^\s]+:[1-9][0-9]*", r.get("proof", "")):
                continue
        pending.add(f["id"])
    return [f for f in issues if f["id"] in pending]


def _review_names(t, cfg):
    return [*cfg["reviewers"], *(["design"] if (t.get("visual") or {}).get("screens") else [])]


def _merge(findings):
    """Merge before filtering so a lower-severity report can protect the issue."""
    rank = {"minor": 0, "major": 1, "critical": 2}
    merged = {}
    for finding in findings:
        current = merged.setdefault(finding["id"], deepcopy(finding))
        if rank[finding["severity"]] > rank[current["severity"]]:
            current["severity"] = finding["severity"]
        if finding.get("protected"):
            current["protected"] = True
    return list(merged.values())


def _issues(findings, verdicts):
    """Missing proof is disputed."""
    issues = []
    for finding in _merge(findings):
        key = finding["id"]
        matches = [v for v in verdicts if v["id"] == key]
        verdict = matches[0] if len(matches) == 1 else {}
        result = verdict.get("verdict") if verdict.get("path") else None
        if result == "REFUTED" and not finding.get("protected") and finding.get("status") != "disputed":
            continue
        issues.append(dict(finding, status="accepted" if result == "CONFIRMED" else "disputed"))
    return issues
