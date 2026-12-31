"""Rule-based route of a plan approval (ADR 0074): `leader`, `plan_approver` or `developer`.

A script, no model: the same feature folder, config and grant give the same route and fired rules. A missing or
unreadable fact never widens the route to `leader`.
Usage: python3 flowy_route.py <feature folder>  ->  `route: X (rules)`
"""
import fnmatch
import importlib.util
import json
import math
import os
import pathlib
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flowy_away  # noqa: E402
from flowy_links import YamlLoadError, load_yaml_json  # noqa: E402
from flowy_scope import section, table, valid_path  # noqa: E402

BIN = os.path.dirname(os.path.realpath(__file__))
SENSITIVE = ["*state*", "*config*", "*schema*", "*flowy.yaml", "*auth*", "*settings*.json", "*migrat*"]
DEVELOPER = [".claude/settings*.json", "*/.claude/settings*.json", "*perm*"]
KEYS = {"sensitive_paths": SENSITIVE, "developer_paths": DEVELOPER}


def listed(path, patterns) -> bool:
    """True when the repo-relative path matches one of the fnmatch patterns (`*` crosses `/`)."""
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


def feature_cost(fdir):
    """(total usd, None) or (None, why): every cost file must parse, else the cost is unreadable."""
    root = pathlib.Path(fdir)
    try:
        if (root / "cost").exists():
            os.listdir(root / "cost")
        for path in sorted([*root.glob("cost/*.json"), *root.glob("tasks/*/cost/*.json")]):
            if not isinstance(json.loads(path.read_text(encoding="utf-8")), dict):
                return None, f"{path.relative_to(root)} is not an object"
        spec = importlib.util.spec_from_file_location("flowy_cost_script", os.path.join(BIN, "flowy-cost.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        total = module.summarize(root)["total"]
        if type(total) not in (int, float):
            raise ValueError(f"total {total!r}")
        return total, None
    except Exception as e:
        return None, f"the feature cost is unreadable: {type(e).__name__}: {e}"


PLAIN_LINE = re.compile(r" *(#.*)?| *(- )?[\w./-]+:( +[\w./:@+ -]*)? *(#.*)?| *- [\w./:@+ -]+ *")


def _plain_without_routing(path):
    """True when the file has no `routing` and only plain block lines (comments, `key: word`, `- word`): no yq is needed."""
    text = read(path)
    return text is not None and "routing" not in text and all(PLAIN_LINE.fullmatch(x) for x in text.splitlines())


def load_lists(fdir):
    """(sensitive, developer, errors): the lists of `routing.*` in the workspace flowy.yaml; errors name the keys."""
    lists = {k: list(v) for k, v in KEYS.items()}
    ws = pathlib.Path(os.path.realpath(fdir)).parent.parent
    path = ws / "flowy.yaml"
    if not path.is_file():
        return lists["sensitive_paths"], lists["developer_paths"], []
    if _plain_without_routing(path):
        return lists["sensitive_paths"], lists["developer_paths"], []
    try:
        data = load_yaml_json(path)
    except (YamlLoadError, OSError):
        return lists["sensitive_paths"], lists["developer_paths"], ["routing"]
    raw = data.get("routing")
    if raw is None:
        return lists["sensitive_paths"], lists["developer_paths"], []
    if not isinstance(raw, dict):
        return lists["sensitive_paths"], lists["developer_paths"], ["routing"]
    errors = []
    for key in KEYS:
        v = raw.get(key)
        if v is None:
            continue
        if isinstance(v, list) and all(isinstance(x, str) and x for x in v):
            lists[key] = v
        else:
            errors.append(f"routing.{key}")
    return lists["sensitive_paths"], lists["developer_paths"], errors


def read(path):
    """Text of the file, or None when it cannot be read."""
    try:
        return pathlib.Path(path).read_text(encoding="utf-8")
    except OSError:
        return None


def frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    out = {}
    for line in (m.group(1).splitlines() if m else []):
        k, _, v = line.partition(":")
        out[k.strip()] = v.strip()
    return out


def plan_paths(plan):
    """(entries, ok): the `- <path>` entries of `## Paths`; ok when there is one and every non-blank line is a valid literal entry."""
    entries, ok = [], True
    for line in section(plan, "Paths", exact=True).splitlines():
        if not line.strip():
            continue
        m = re.fullmatch(r"- (\S+)", line.rstrip())
        if m:
            entries.append(m.group(1))
            ok = ok and valid_path(m.group(1))
        else:
            ok = False
    return entries, ok and bool(entries)


def _open_items(text):
    for line in section(text, "Open questions").splitlines():
        if re.match(r"\s*(?:[-*]|\d+\.)\s+\S", line) and "(answer:" not in line:
            return True
    return False


def open_decision(fdir, plan):
    root = pathlib.Path(fdir)
    if (root / "0_specs.md").exists():
        specs = read(root / "0_specs.md")
        if specs is None or _open_items(specs):
            return True
    if _open_items(plan):
        return True
    for cells in table(section(plan, "Decisions")):
        if len(cells) > 1 and cells[1].startswith("OPEN:"):
            return True
    try:
        return any(p.suffix == ".md" for p in (root / "adr").glob("*.md")) if (root / "adr").exists() else False
    except OSError:
        return True


def _num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and not isinstance(v, bool) else None


def _budget_fires(fdir, fm, grant):
    plan_budget = _num(fm.get("budget_usd"))
    if plan_budget is None:
        return True
    total, why = feature_cost(fdir)
    if why or total >= plan_budget:
        return True
    if grant is not None:
        try:
            remaining = float(grant["budget_usd"]) - float(flowy_away.budget_spent(grant))
        except Exception:
            return True
        if not math.isfinite(remaining) or remaining <= 0 or plan_budget > remaining:
            return True
    return False


def route(fdir, grant=None, budget=True):
    """(route, rules): the route of the plan in the feature folder and the names of the rules that fired."""
    leader_rules, dev_rules = [], []
    sens, dev, errors = load_lists(fdir)
    dev_rules += errors
    plan = read(pathlib.Path(fdir) / "1_plan.md")
    if plan is None:
        return "developer", ["plan"] + dev_rules
    fm = frontmatter(plan)
    if fm.get("risk") != "low":
        leader_rules.append("risk")
    rows = [c for c in table(section(plan, "Tasks")) if c and c[0].isdigit()]
    if len(rows) != 1:
        leader_rules.append("tasks")
    if open_decision(fdir, plan):
        leader_rules.append("open_decision")
    if not section(plan, "Complexity").strip().lower().startswith("none:"):
        leader_rules.append("complexity")
    if fm.get("developer_only") != "none":
        dev_rules.append("developer_only")
    entries, ok = plan_paths(plan)
    if ok:
        try:
            repo = json.loads((pathlib.Path(fdir) / "state.json").read_text(encoding="utf-8")).get("repo")
            ok = isinstance(repo, str) and bool(repo) and not any((pathlib.Path(repo) / e).is_dir() for e in entries)
        except (OSError, ValueError, AttributeError):
            ok = False
    if not ok:
        leader_rules.append("paths")
    if any(listed(e, sens) for e in entries):
        leader_rules.append("sensitive_paths")
    if any(listed(e, dev) for e in entries):
        dev_rules.append("developer_paths")
    if budget and _budget_fires(fdir, fm, grant):
        dev_rules.append("budget")
    rules = dev_rules + leader_rules
    return ("developer" if dev_rules else "plan_approver" if leader_rules else "leader"), rules


def refusal_text(route_name, rules):
    return f"route {route_name} (rules: {', '.join(rules) or 'none'})"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: flowy_route.py <feature folder>")
    r, fired = route(sys.argv[1], flowy_away.active_grant())
    print(f"route: {r} ({', '.join(fired)})")
