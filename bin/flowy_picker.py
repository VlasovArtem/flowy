"""Inline keyboard menus, autocomplete selectors, and wizard UI for setup commands."""

import os
import select
import shutil
import sys
import termios
import threading
import time
import tty
import unicodedata


def _use_color():
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _ansi(code, text):
    return f"\x1b[{code}m{text}\x1b[0m" if _use_color() else text


def bold(text): return _ansi("1", text)
def dim(text): return _ansi("2", text)
def cyan(text): return _ansi("36", text)
def magenta(text): return _ansi("35", text)
def green(text): return _ansi("32", text)
def yellow(text): return _ansi("33", text)
def red(text): return _ansi("31", text)


EMBLEM = (
    r"   ___ _                    ",
    r"  / __| |_____ __ ___  _    ",
    r" | _| | / _ \ V  V / || |   ",
    r" |_|  |_\___/\_/\_/ \_, |   ",
    r"                    |__/    ",
)


def print_banner(title="flowy init", subtitle="Global setup & update", note=None):
    """Print the Flowy emblem and wizard header."""
    print()
    for idx, line in enumerate(EMBLEM):
        print(cyan(line) if idx < 3 else magenta(line))
    print(f"{cyan('┌')}  {bold(title)}  {dim('· ' + subtitle)}")
    if note:
        print(f"{dim('│')}  {yellow('Note:')} {note}")
    print(dim("│"))


def print_step(number, total, title):
    print(f"{cyan('◆')}  {bold(f'Step {number}/{total} · {title}')}")


def print_info(text):
    print(f"{dim('│')}  {text}")


def print_done(label, value):
    print(f"{green('◇')}  {label}: {cyan(value)}")


def print_warn(text):
    print(f"{yellow('▲')}  {yellow(text)}")


def print_footer(text):
    print(dim("│"))
    print(f"{green('└')}  {bold(text)}")
    print()


def run_with_spinner(label, fn):
    """Run fn() in a thread while showing an inline spinner on a TTY."""
    if not sys.stdout.isatty():
        return fn()
    result = []
    error = []

    def worker():
        try:
            result.append(fn())
        except BaseException as exc:
            error.append(exc)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    idx = 0
    while thread.is_alive():
        frame = cyan(frames[idx % len(frames)])
        sys.stdout.write(f"\r{dim('│')}  {frame} {label}")
        sys.stdout.flush()
        idx += 1
        thread.join(0.08)
    sys.stdout.write(f"\r\x1b[2K{dim('│')}  {green('✓')} {label}\n")
    sys.stdout.flush()
    if error:
        raise error[0]
    return result[0]


def filter_options(items, query):
    """Rank (value, description) pairs: exact match, prefix match, then substring match."""
    pairs = list(items)
    needle = query.strip().lower()
    if not needle:
        return pairs
    exact, prefix, contains = [], [], []
    for val, desc in pairs:
        lv = val.lower()
        ld = (desc or "").lower()
        if lv == needle:
            exact.append((val, desc))
        elif lv.startswith(needle):
            prefix.append((val, desc))
        elif needle in lv or needle in ld:
            contains.append((val, desc))
    return exact + prefix + contains


def read_key(fd):
    key = os.read(fd, 1)
    if key in (b"", b"\x04"):
        raise EOFError
    if key == b"\x03":
        raise KeyboardInterrupt
    if key == b"\x1b":
        sequence = b""
        for _ in range(8):
            if not select.select([fd], [], [], 0.05)[0]:
                break
            char = os.read(fd, 1)
            sequence += char
            if char not in b"[O0123456789;":
                break
        if not sequence:
            return "esc"
        return {
            b"[A": "up", b"OA": "up",
            b"[B": "down", b"OB": "down",
            b"[C": "right", b"OC": "right",
            b"[D": "left", b"OD": "left",
        }.get(sequence)
    return {
        b"\r": "enter", b"\n": "enter",
        b" ": "toggle",
        b"\t": "tab",
        b"-": "earlier", b"+": "later",
        b"\x7f": "backspace", b"\x08": "backspace",
        b"\x15": "clear",
    }.get(key)


def _read_raw_event(fd):
    """Read a key event including printable text characters for autocomplete."""
    first = os.read(fd, 1)
    if first in (b"", b"\x04"):
        raise EOFError
    if first == b"\x03":
        raise KeyboardInterrupt
    if first == b"\x1b":
        sequence = b""
        for _ in range(8):
            if not select.select([fd], [], [], 0.05)[0]:
                break
            char = os.read(fd, 1)
            sequence += char
            if char not in b"[O0123456789;":
                break
        if not sequence:
            return ("esc", "")
        mapped = {
            b"[A": "up", b"OA": "up",
            b"[B": "down", b"OB": "down",
            b"[C": "right", b"OC": "right",
            b"[D": "left", b"OD": "left",
        }.get(sequence)
        return (mapped, "")
    special = {
        b"\r": "enter", b"\n": "enter",
        b"\t": "tab",
        b"\x7f": "backspace", b"\x08": "backspace",
        b"\x15": "clear",
    }.get(first)
    if special:
        return (special, "")
    # Handle UTF-8 multi-byte printable characters
    buf = first
    lead = first[0]
    need = 0
    if lead >= 0xF0:
        need = 3
    elif lead >= 0xE0:
        need = 2
    elif lead >= 0xC0:
        need = 1
    for _ in range(need):
        if select.select([fd], [], [], 0.05)[0]:
            buf += os.read(fd, 1)
    try:
        ch = buf.decode("utf-8")
    except UnicodeDecodeError:
        return (None, "")
    if ch.isprintable():
        return ("char", ch)
    return (None, "")


def fit_line(line, limit):
    result = []
    i = 0
    n = len(line)
    while i < n:
        # Preserve ANSI SGR escape sequences without counting them toward visible width
        if line[i] == "\x1b" and i + 1 < n and line[i + 1] == "[":
            end = i + 2
            while end < n and line[end] not in "mKHJ":
                end += 1
            if end < n:
                result.append(line[i:end + 1])
                i = end + 1
                continue
        char = line[i]
        i += 1
        if not char.isprintable():
            char = "?"
        width = 0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        if width > limit:
            break
        result.append(char)
        limit -= width
    return "".join(result)


def pick(title, options, *, cursor=0, checked=None):
    """Return one option index, or checked option indices in fallback order."""
    ordered = list(checked) if checked is not None else None
    fd = sys.stdin.fileno()
    settings = termios.tcgetattr(fd)
    drawn = 0

    def clear():
        if drawn:
            sys.stdout.write(f"\x1b[{drawn}F\x1b[J")

    try:
        tty.setcbreak(fd, termios.TCSANOW)
        while True:
            columns, height = shutil.get_terminal_size()
            visible = max(1, height - 5)
            start = max(0, min(cursor - visible // 2, len(options) - visible))
            header = f"{title} [{start + 1}–{min(start + visible, len(options))} of {len(options)}]" if len(options) > visible else title
            lines = [f"{cyan('◆')}  {bold(header)}"]
            ranks = {index: rank for rank, index in enumerate(ordered or [], 1)}
            for index in range(start, min(start + visible, len(options))):
                active = cursor == index
                mark = cyan("❯") if active else " "
                box = ""
                if ordered is not None:
                    box = f"[x] {ranks[index]}. " if index in ranks else "[ ]    "
                    if active:
                        box = green(box) if index in ranks else cyan(box)
                    elif index in ranks:
                        box = green(box)
                    else:
                        box = dim(box)
                label = bold(options[index]) if active else options[index]
                lines.append(f"{dim('│')} {mark} {box}{label}")
            hint = "↑/↓ Move  Enter Confirm"
            if ordered is not None:
                lines.append(f"{dim('│')}  {dim(hint)}")
                lines.append(f"{dim('│')}  {dim('Space Check/uncheck  -/+ Move checked backup earlier/later')}")
            else:
                lines.append(f"{dim('│')}  {dim(hint)}")
            clear()
            print("\n".join(fit_line(line, max(1, columns - 1)) for line in lines), flush=True)
            drawn = len(lines)

            key = read_key(fd)
            if key == "enter":
                return cursor if ordered is None else ordered
            if key in ("up", "down"):
                cursor = (cursor + (-1 if key == "up" else 1)) % len(options)
            elif ordered is not None and key == "toggle":
                if cursor in ordered:
                    ordered.remove(cursor)
                else:
                    ordered.append(cursor)
            elif ordered is not None and cursor in ordered and key in ("earlier", "later"):
                rank = ordered.index(cursor)
                target = rank + (-1 if key == "earlier" else 1)
                if 0 <= target < len(ordered):
                    ordered[rank], ordered[target] = ordered[target], ordered[rank]
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, settings)
        clear()
        sys.stdout.flush()


def confirm_toggle(title, *, default=True, hint=""):
    """Inline Yes / No selector with arrow keys, y/n, or Space."""
    value = bool(default)
    fd = sys.stdin.fileno()
    settings = termios.tcgetattr(fd)
    drawn = 0

    def clear():
        if drawn:
            sys.stdout.write(f"\x1b[{drawn}F\x1b[J")

    try:
        tty.setcbreak(fd, termios.TCSANOW)
        while True:
            columns, _ = shutil.get_terminal_size()
            yes_pill = f"{green('● Yes')}" if value else dim("○ Yes")
            no_pill = f"{red('● No')}" if not value else dim("○ No")
            lines = [f"{cyan('◆')}  {bold(title)}"]
            if hint:
                lines.append(f"{dim('│')}  {dim(hint)}")
            lines.append(f"{dim('│')}  {yes_pill}   {no_pill}   {dim('(←/→ or y/n · Enter Confirm)')}")
            clear()
            print("\n".join(fit_line(line, max(1, columns - 1)) for line in lines), flush=True)
            drawn = len(lines)

            ev, ch = _read_raw_event(fd)
            if ev == "enter":
                return value
            if ev in ("left", "right", "up", "down", "tab"):
                value = not value
            elif ev == "char":
                low = ch.lower()
                if low == "y":
                    return True
                if low == "n":
                    return False
                if ch == " ":
                    value = not value
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, settings)
        clear()
        sys.stdout.flush()


def autocomplete(title, items, *, current="", allow_custom=True, hint="", validator=None):
    """Inline type-to-filter autocomplete selector for providers and models.

    Starts with an empty filter so all options are visible right away (with `current`
    highlighted). Typing filters live, Tab completes, and Enter confirms.
    Returns the chosen string value, or None if cancelled with Esc.
    """
    query = ""
    cursor = next((i for i, (v, _) in enumerate(items) if v == current), 0)
    navigated = True
    error = ""
    fd = sys.stdin.fileno()
    settings = termios.tcgetattr(fd)
    drawn = 0

    def clear():
        if drawn:
            sys.stdout.write(f"\x1b[{drawn}F\x1b[J")

    try:
        tty.setcbreak(fd, termios.TCSANOW)
        while True:
            filtered = filter_options(items, query)
            if filtered:
                cursor = max(0, min(cursor, len(filtered) - 1))
            else:
                cursor = 0

            columns, height = shutil.get_terminal_size()
            max_rows = max(1, min(8, height - 7))
            start = max(0, min(cursor - max_rows // 2, max(0, len(filtered) - max_rows)))

            # Inline ghost completion when query is a prefix of the highlighted item
            ghost = ""
            if query and filtered:
                top_val = filtered[cursor][0]
                if top_val.lower().startswith(query.lower()) and len(top_val) > len(query):
                    ghost = dim(top_val[len(query):])

            lines = [f"{cyan('◆')}  {bold(title)}"]
            if hint:
                lines.append(f"{dim('│')}  {dim(hint)}")
            if query:
                prompt_line = f"{dim('│')}  {cyan('❯')} {bold(query)}{ghost}{cyan('▏')}"
            else:
                placeholder = f"current: {current} · type to filter" if current else "type to filter or ↑/↓ to select"
                prompt_line = f"{dim('│')}  {cyan('❯')} {cyan('▏')}{dim(placeholder)}"
            lines.append(prompt_line)

            if filtered:
                for idx in range(start, min(start + max_rows, len(filtered))):
                    val, desc = filtered[idx]
                    active = idx == cursor
                    bullet = cyan("●") if active else dim("○")
                    val_disp = val if val else "(profile default)"
                    val_text = bold(cyan(val_disp)) if active else val_disp
                    desc_text = f"  {dim(desc)}" if desc else ""
                    lines.append(f"{dim('│')}  {bullet} {val_text}{desc_text}")
                if len(filtered) > max_rows:
                    lines.append(f"{dim('│')}  {dim(f'  … {len(filtered)} matches ({start + 1}–{min(start + max_rows, len(filtered))})')}")
            else:
                msg = "No preset match — Enter uses your custom value" if allow_custom else "No matching option"
                lines.append(f"{dim('│')}  {dim(msg)}")

            if error:
                lines.append(f"{dim('│')}  {red(error)}")
            footer = "Type to filter · ↑/↓ Move · Tab Complete · Enter Confirm · Esc Back"
            lines.append(f"{dim('│')}  {dim(footer)}")

            clear()
            print("\n".join(fit_line(line, max(1, columns - 1)) for line in lines), flush=True)
            drawn = len(lines)

            ev, ch = _read_raw_event(fd)
            error = ""
            if ev == "esc":
                return None
            if ev == "up" and filtered:
                cursor = (cursor - 1) % len(filtered)
                navigated = True
            elif ev == "down" and filtered:
                cursor = (cursor + 1) % len(filtered)
                navigated = True
            elif ev == "tab" and filtered:
                query = filtered[cursor][0]
                navigated = True
            elif ev == "backspace":
                query = query[:-1]
                cursor = 0
                navigated = not query
            elif ev == "clear":
                query = ""
                cursor = 0
                navigated = True
            elif ev == "char":
                query += ch
                cursor = 0
                navigated = False
            elif ev == "enter":
                typed = query.strip()
                if not allow_custom:
                    allowed = [v for v, _ in items]
                    if typed in allowed:
                        chosen = typed
                    elif filtered:
                        chosen = filtered[cursor][0]
                    else:
                        error = f"Choose one of: {', '.join(allowed)}"
                        continue
                else:
                    if navigated and filtered:
                        chosen = filtered[cursor][0]
                    elif typed:
                        chosen = typed
                    elif filtered:
                        chosen = filtered[cursor][0]
                    else:
                        chosen = ""
                if validator:
                    try:
                        chosen = validator(chosen)
                    except ValueError as err:
                        error = str(err)
                        continue
                return chosen
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, settings)
        clear()
        sys.stdout.flush()
