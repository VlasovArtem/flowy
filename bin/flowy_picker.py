"""Inline keyboard menus for the setup commands."""

import os
import select
import shutil
import sys
import termios
import tty
import unicodedata


def read_key(fd):
    key = os.read(fd, 1)
    if key in (b"", b"\x04"):
        raise EOFError
    if key == b"\x1b":
        sequence = b""
        for _ in range(8):
            if not select.select([fd], [], [], 0.05)[0]:
                break
            char = os.read(fd, 1)
            sequence += char
            if char not in b"[O0123456789;":
                break
        return {b"[A": "up", b"OA": "up", b"[B": "down", b"OB": "down"}.get(sequence)
    return {b"\r": "enter", b"\n": "enter", b" ": "toggle", b"-": "earlier", b"+": "later"}.get(key)


def fit_line(line, limit):
    result = []
    for char in line:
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
            visible = max(1, height - 4)
            start = max(0, min(cursor - visible // 2, len(options) - visible))
            line = f"{title} [{start + 1}–{min(start + visible, len(options))} of {len(options)}]" if len(options) > visible else title
            lines = [line]
            ranks = {index: rank for rank, index in enumerate(ordered or [], 1)}
            for index in range(start, min(start + visible, len(options))):
                mark = ">" if cursor == index else " "
                box = ""
                if ordered is not None:
                    box = f"[x] {ranks[index]}. " if index in ranks else "[ ]    "
                lines.append(f"{mark} {box}{options[index]}")
            lines.append("↑/↓ Move  Enter Confirm")
            if ordered is not None:
                lines.append("Space Check/uncheck  -/+ Move checked backup earlier/later")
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
