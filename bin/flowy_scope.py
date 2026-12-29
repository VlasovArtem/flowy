"""The scope of a task: the paths in the Files table of its 0_plan.md (ADR 0019).

A row names one literal repo-relative file, bare (no spaces) or in backticks; `[ ] { }` are ordinary characters.
"""
import re


def section(text, heading, exact=False):
    """Lines of a `## heading` section (up to the next `## `).

    By default the heading is a case-insensitive prefix; with exact=True the line must be `## heading` itself.
    Lines inside a fenced code block (``` or ~~~) are never headings.
    """
    if exact:
        is_start = re.compile(rf"## {re.escape(heading)}[ \t\r]*\n?\Z").match
    else:
        is_start = re.compile(rf"(?i:##\s+{re.escape(heading)})[^\n]*\n").match
    body = None
    fence = None  # (char, length) of the open fence
    for line in text.splitlines(keepends=True):
        bare = line.rstrip("\r\n")
        if fence:
            m = re.fullmatch(r" {0,3}(`+|~+)[ \t]*", bare)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1]:
                fence = None
        else:
            m = re.match(r" {0,3}(`{3,}|~{3,})(.*)$", bare)
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                fence = (m.group(1)[0], len(m.group(1)))
            elif body is None:
                if is_start(line):
                    body = []
                continue
            elif re.match(r"##\s", line):
                break
        if body is not None:
            body.append(line)
    return "".join(body) if body is not None else ""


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


VISUAL_CHECK = re.compile(r"\bscreen\s+`?([A-Za-z0-9_.-]+?)`?\s*:\s*diff\s*(?:≤|<=)\s*(\d+(?:\.\d*)?(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?)(?![\w%]|\.\d)")
AC_LINE = re.compile(r"\s*(?:[-*]\s+|\d+\.\s+)?\*{0,2}(AC-\d+)\b")


def visual_checks(text):
    """[(screen, score)] of every `screen <name>: diff ≤ <score>` in text."""
    return [(m.group(1), float(m.group(2))) for m in VISUAL_CHECK.finditer(text)]


def ac_texts(specs):
    """{"AC-n": text} of the Acceptance criteria section; indented lines continue an AC."""
    out, cur = {}, None
    for line in section(specs, "Acceptance criteria").splitlines():
        m = AC_LINE.match(line)
        if m:
            cur = m.group(1)
            out[cur] = line.strip()
        elif cur and line.strip() and line[:1] in " \t":
            out[cur] += " " + line.strip()
        else:
            cur = None
    return out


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


def approves(answer):
    """True when the answer is an approval: yes, allow, approve or ok, with only punctuation around it."""
    return isinstance(answer, str) and re.fullmatch(r"\W*(yes|allow|approve|ok)\W*", answer, re.I) is not None


def add_scope_row(plan_text, path, why):
    """plan_text with a `changed` Files row for path added; unchanged when it is a row; None when path is no valid literal file."""
    if not isinstance(path, str) or "|" in path or literal_path(path) is None:
        return None
    if path in parse_scope(plan_text)[0]:
        return plan_text
    body = section(plan_text, "Files", exact=True)
    if not body:
        return None
    start = plan_text.index(body)
    lines = body.splitlines(keepends=True)
    last = None
    for k, line in enumerate(lines):
        if line.strip().startswith("|"):
            last = k
        elif last is not None:
            break
    if last is None:
        return None
    row_line = lines[last]
    eol = row_line[len(row_line.rstrip("\r\n")):]
    if not eol:
        eol = "\r\n" if "\r\n" in body else "\n"
        lines[last] += eol
    why = " ".join(str(why).replace("|", "/").split())
    lines.insert(last + 1, f"| {path} | changed | {why} |{eol if row_line.endswith(chr(10)) or last + 1 < len(lines) else ''}")
    return plan_text[:start] + "".join(lines) + plan_text[start + len(body):]
