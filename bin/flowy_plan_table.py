"""The `## Tasks` table of 1_plan.md and which of its rows are not registered in state.tasks."""
import pathlib
import re

ROW_NUM_RE = re.compile(r"\d+[a-z]*")


def parse_plan_table(plan_path):
    """Return ordered list of (task_num_str, summary) from `## Tasks` table in 1_plan.md."""
    plan_path = pathlib.Path(plan_path)
    if not plan_path.exists():
        return []
    lines = plan_path.read_text().splitlines()
    in_tasks = False
    rows = []
    saw_sep = False
    for line in lines:
        s = line.strip()
        if s.startswith("## "):
            if in_tasks:
                break
            in_tasks = s[3:].strip().lower() == "tasks"
            continue
        if not in_tasks or not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < 2:
            continue
        if all(set(c) <= set("-: ") for c in cells):
            saw_sep = True
            continue
        if not saw_sep:
            continue
        num = cells[0]
        if ROW_NUM_RE.fullmatch(num):
            rows.append((num, cells[1]))
    return rows


def unregistered_rows(fdir, state):
    """Row numbers of the plan table that are not keys of state.tasks."""
    registered = state.get("tasks") or {}
    return [num for num, _ in parse_plan_table(pathlib.Path(fdir) / "1_plan.md") if num not in registered]
