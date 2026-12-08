"""flowy version source and changelog parser (stdlib only).

CLI: python3 -I bin/flowy_version.py version | upgrade-notes [--from V] [--to V]
"""
import argparse
import json
import os
import pathlib
import re
import signal
import subprocess
import sys

VER = re.compile(r"^\d+\.\d+\.\d+$")
HEADING = re.compile(r"^## (\d+\.\d+\.\d+) - (\d{4}-\d\d-\d\d)$")


def ROOT():
    env = os.environ.get("FLOWY_VERSION_ROOT")
    return pathlib.Path(env) if env else pathlib.Path(__file__).resolve().parent.parent


def key(v):
    return tuple(int(p) for p in v.split("."))


def read_version(root):
    path = pathlib.Path(root) / "VERSION"
    try:
        v = path.read_text().strip()
    except OSError as e:
        raise ValueError(f"cannot read VERSION: {e.strerror or e}")
    if not VER.match(v):
        raise ValueError(f"VERSION must be MAJOR.MINOR.PATCH, got {v!r}")
    return v


def _git(root, *args):
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise OSError("git failed")
    return r.stdout.strip()


def short_sha(root, version):
    """'+<sha>' when HEAD is not the commit tagged v<version>, else ''. Any git failure: ''."""
    try:
        sha = _git(root, "rev-parse", "--short=7", "HEAD")
        head = _git(root, "rev-parse", "HEAD")
        try:
            tagged = _git(root, "rev-parse", "-q", "--verify", f"refs/tags/v{version}^{{commit}}")
        except OSError:
            tagged = None
        return "" if tagged == head else "+" + sha
    except (OSError, ValueError):
        return ""


def parse_changelog(text):
    """-> [(version, date, steps)] newest first; steps [] when the list is `none`."""
    entries, cur = [], None
    for line in text.splitlines():
        if line.startswith("## "):
            m = HEADING.match(line)
            if not m:
                raise ValueError(f"CHANGELOG.md: malformed heading {line!r} (want '## X.Y.Z - YYYY-MM-DD')")
            cur = {"v": m.group(1), "date": m.group(2), "has_upgrade": False, "in_upgrade": False, "steps": []}
            entries.append(cur)
        elif cur is None:
            continue
        elif line.startswith("#"):
            cur["in_upgrade"] = line.strip() == "### Upgrade"
            cur["has_upgrade"] = cur["has_upgrade"] or cur["in_upgrade"]
        elif cur["in_upgrade"] and line.startswith("- "):
            cur["steps"].append(line[2:].strip())
    out = []
    for e in entries:
        if not e["has_upgrade"] or not e["steps"]:
            raise ValueError(f"CHANGELOG.md: section {e['v']} has no '### Upgrade' list (use '- none')")
        if "none" in e["steps"] and len(e["steps"]) > 1:
            raise ValueError(f"CHANGELOG.md: section {e['v']} mixes 'none' with other Upgrade items")
        out.append((e["v"], e["date"], [] if e["steps"] == ["none"] else e["steps"]))
    for (a, _, _), (b, _, _) in zip(out, out[1:]):
        if a == b:
            raise ValueError(f"CHANGELOG.md: duplicate section {a}")
        if key(a) < key(b):
            raise ValueError(f"CHANGELOG.md: sections out of order ({a} before {b}); newest first")
    return out


def notes(entries, frm, to):
    sel = [(v, s) for v, _, s in entries if key(frm) < key(v) <= key(to) and s]
    return sorted(sel, key=lambda e: key(e[0]))


def state_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.environ.get("HOME", ""), ".config")
    return pathlib.Path(base) / "flowy" / "state.json"


def acked():
    try:
        v = json.loads(state_path().read_text()).get("acked")
    except (OSError, ValueError, AttributeError):
        return None
    return v if isinstance(v, str) and VER.match(v) else None


def _entries(root):
    """Parsed CHANGELOG entries, or None when it is missing, unreadable or malformed."""
    try:
        return parse_changelog((pathlib.Path(root) / "CHANGELOG.md").read_text())
    except (OSError, ValueError):
        return None


def read_changelog_ok(root):
    return _entries(root) is not None


def load_state(path):
    """The state dict; {} for a missing, unreadable, corrupt or non-object file."""
    try:
        data = json.loads(pathlib.Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(path, data):
    """Atomic write (temp file in the same dir, then rename). False on failure, nothing left behind."""
    path = pathlib.Path(path)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, indent=2) + "\n")
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def changelog_body(text, version):
    """The text of the version's section, without its heading and surrounding blank lines."""
    lines, found = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            if found:
                break
            found = line.startswith(f"## {version} ")
        elif found:
            lines.append(line)
    if not found:
        raise ValueError(f"CHANGELOG.md: no section {version}")
    return "\n".join(lines).strip()


def run_git_bounded(root, args, timeout, env=None):
    """git stdout (stripped); TimeoutError kills the whole process group, OSError on failure. Never prompts on stdin."""
    p = subprocess.Popen(["git", "-C", str(root), *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, start_new_session=True, env=env)
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.communicate()
        raise TimeoutError(f"git {args[0]} timed out")
    if p.returncode != 0:
        raise OSError(f"git {args[0]} failed")
    return out.strip()


def read_version_ok(root):
    try:
        read_version(root)
        return True
    except ValueError:
        return False


def doctor_notes(ok, root, state_path):
    """Output lines for `flowy doctor`; records the installed version as acknowledged only when ok."""
    entries = _entries(root)
    if entries is None:
        return []
    try:
        installed = read_version(root)
    except ValueError:
        return []
    state = load_state(state_path)
    old = state.get("acked")
    if not (isinstance(old, str) and VER.match(old)):
        old = None
    lines = []
    if old is not None and old != installed:
        if old not in {v for v, _, _ in entries}:
            lines.append(f"warn acknowledged {old} is not in CHANGELOG.md; upgrade steps skipped")
        elif key(old) < key(installed):
            lines.append(f"note upgraded {old} -> {installed}")
            for v, steps in notes(entries, old, installed):
                lines.append(f"{v}:")
                lines += [f"  - {s}" for s in steps]
    if ok and old != installed:
        state["acked"] = installed
        if not save_state(state_path, state):
            lines.append(f"warn cannot write {state_path}; the upgrade note will repeat")
    return lines


def cmd_version(args):
    root = ROOT()
    v = read_version(root)
    print(f"flowy {v}{short_sha(root, v)}")
    return 0


def cmd_notes(args):
    root = ROOT()
    installed = read_version(root)
    try:
        text = (root / "CHANGELOG.md").read_text()
    except OSError as e:
        raise ValueError(f"cannot read CHANGELOG.md: {e.strerror or e}")
    entries = parse_changelog(text)
    known = {v for v, _, _ in entries}
    for name, val in (("--from", args.frm), ("--to", args.to)):
        if val is not None and not VER.match(val):
            raise ValueError(f"{name} must be MAJOR.MINOR.PATCH, got {val!r}")
    to = args.to or installed
    frm = args.frm
    if frm is None:
        frm = acked() or installed
        if key(frm) > key(to):
            print(f"nothing to do (acknowledged {frm} is newer than installed {to})")
            return 0
    elif key(frm) > key(to):
        raise ValueError(f"--from {frm} is newer than --to {to}")
    for v in (frm, to):
        if v not in known:
            raise ValueError(f"version {v} is not in CHANGELOG.md")
    sel = notes(entries, frm, to)
    if not sel:
        print("nothing to do")
        return 0
    for v, steps in sel:
        print(f"{v}:")
        for s in steps:
            print(f"  - {s}")
    return 0


def notice(root, state_path, cfg_path, env, tty):
    """Print the update notice from the cache; spawn a detached refresh when stale. Never raises."""
    return None  # not implemented


def refresh(root, state_path):
    """Update the cached latest tag from `git ls-remote --tags origin`. Never raises."""
    return None  # not implemented


def main(argv=None):
    p = argparse.ArgumentParser(prog="flowy")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("version").set_defaults(fn=cmd_version)
    n = sub.add_parser("upgrade-notes")
    n.add_argument("--from", dest="frm")
    n.add_argument("--to")
    n.set_defaults(fn=cmd_notes)
    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except (ValueError, OSError) as e:
        print(f"flowy: {e}".splitlines()[0], file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
