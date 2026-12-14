"""The scope of a task: the paths in the Files table of its 0_plan.md (ADR 0019).

A row names one literal repo-relative file, bare (no spaces) or in backticks; `[ ] { }` are ordinary characters.
"""
import re


def section(text, heading, exact=False):
    """Lines of a `## heading` section (up to the next `## `).

    By default the heading is a case-insensitive prefix; with exact=True the line must be `## heading` itself.
    """
    start = rf"^## {re.escape(heading)}[ \t]*$\n?" if exact else rf"(?i:^##\s+{re.escape(heading)})[^\n]*\n"
    m = re.search(rf"{start}(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    return m.group(1) if m else ""


def table(body):
    """Rows of the first markdown table in body, as lists of cells (header and rule skipped)."""
    rows = []
    for line in body.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            if rows:
                break
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        rows.append(cells)
    return rows[1:] if rows else []


def literal_path(cell):
    """The path a first-column cell names, or None when it is not one literal repo-relative file path."""
    quoted = re.fullmatch(r"`([^`]*)`", cell)
    path = quoted.group(1) if quoted else cell
    if not quoted and re.search(r"[\s,`]", path):
        return None
    if re.search(r"[*?]", path) or path.startswith("./"):
        return None
    if any(part in ("", ".", "..") for part in path.split("/")):  # empty: also "", a leading or a trailing "/"
        return None
    return path


def parse_scope(plan_text):
    """(rows, errors): rows maps path -> kind (lower case); each error quotes the refused cell."""
    rows, errors = {}, []
    cells_list = table(section(plan_text, "Files", exact=True))
    for cells in cells_list:
        path = literal_path(cells[0])
        if path is None:
            errors.append(f"Files row is not one literal repo-relative file path: {cells[0]!r}")
        else:
            rows[path] = cells[1].lower() if len(cells) > 1 else ""
    if not cells_list:
        errors.append("no Files table with rows: add a `## Files` section to 0_plan.md")
    return rows, errors
