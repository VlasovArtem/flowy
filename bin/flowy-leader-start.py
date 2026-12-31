#!/usr/bin/env python3
"""Start a team-leader session, or one feature session of a leader, from its brief template (docs/leader.md).

flowy-leader-start.py leader  --milestone M [--title T] [--checkout DIR] [--handover] [--model M]
flowy-leader-start.py feature --milestone M ISSUE [CONTEXT] [--checkout DIR] [--leader SESSION:PANE] [--model M]

`leader` refuses while a session named <M>-leader exists; --handover replaces that leader.
`feature` is run by the leader: its own address is the default --leader."""
import argparse
import json
import os
import pathlib
import shlex
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import flowy_leader  # noqa: E402

FL = flowy_leader.FL
FORMS = FL / "skills" / "flowy-feature" / "forms"


def render(template, values):
    for key, value in values.items():
        template = template.replace("{{" + key + "}}", value)
    return template


def feature_brief(issue, milestone, leader, context=""):
    text = render((FORMS / "leader_feature_brief.md").read_text(), {
        "ISSUE": issue, "MILESTONE": milestone, "LEADER": leader, "FLOWY": str(FL)})
    return text + (f"- Context: {context}\n" if context else "")


def leader_brief(milestone, title, checkout, notes, previous):
    text = render((FORMS / "leader_brief.md").read_text(), {
        "MILESTONE": milestone, "TITLE": f' "{title}"' if title else "", "CHECKOUT": checkout,
        "NOTES": notes, "FLOWY": str(FL)})
    if previous:
        text += (f"- You replace the leader in agterm session {previous}. Read the notes file, then close that "
                 "session (only that one) before you start any work.\n")
    return text


def session_command(brief, model=None):
    flag = f" --model {shlex.quote(model)}" if model else ""
    inner = f'claude{flag} "$(cat {shlex.quote(str(brief))})"'
    return "zsh -lc " + shlex.quote(inner)


def agtermctl(*args):
    p = subprocess.run(["agtermctl", *args], capture_output=True, text=True, timeout=40)
    if p.returncode != 0:
        raise flowy_leader.LeaderError(f"agtermctl {' '.join(args[:2])}: {(p.stderr or p.stdout).strip()}")
    return p.stdout


def named_sessions(socket, name):
    tree = json.loads(agtermctl("tree", "--socket", socket, "--json"))
    return [s for s in flowy_leader.sessions(tree) if s.get("name") == name]


def start(name, checkout, brief_text, brief_path, model):
    socket, workspace = flowy_leader.agterm_env("AGTERM_SOCKET", "AGTERM_WORKSPACE_ID")
    brief_path.write_text(brief_text)
    agtermctl("session", "new", "--socket", socket, "--cwd", checkout, "--workspace", workspace, "--name", name,
              "--no-select", "--command", session_command(brief_path, model))
    time.sleep(float(os.environ.get("FLOWY_LEADER_WAIT") or 8))
    found = named_sessions(socket, name)
    if not found:
        raise flowy_leader.LeaderError(f"session {name} is not there: it ended at once (is claude on the login PATH?)")
    for s in found:
        print(json.dumps({"id": s.get("id"), "cmd": (s.get("foreground") or [None])[0], "status": s.get("status")}))


def parse(argv):
    parser = argparse.ArgumentParser(prog="flowy-leader-start", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--milestone", required=True, help="short label, the prefix of the session names (m3)")
    common.add_argument("--checkout", default=".", help="the service repo of the milestone (default: here)")
    common.add_argument("--model", help="claude model of the new session (default: claude's own)")
    sub = parser.add_subparsers(dest="what", required=True)
    leader = sub.add_parser("leader", parents=[common])
    leader.add_argument("--title", default="", help="the GitHub milestone title")
    leader.add_argument("--handover", action="store_true", help="replace the running leader of this milestone")
    feature = sub.add_parser("feature", parents=[common])
    feature.add_argument("issue")
    feature.add_argument("context", nargs="?", default="")
    feature.add_argument("--leader", help="SESSION:PANE the feature session reports to (default: this pane)")
    return parser.parse_args(argv)


def run(a):
    milestone = flowy_leader.label(a.milestone)
    checkout = str(pathlib.Path(a.checkout).resolve())
    folder = flowy_leader.leader_dir(checkout, milestone)
    if a.what == "feature":
        if not a.issue.isdigit():
            raise flowy_leader.LeaderError(f"ISSUE must be a GitHub issue number, got {a.issue!r}")
        address = a.leader or ":".join(flowy_leader.agterm_env("AGTERM_SESSION_ID", "AGTERM_PANE_ID"))
        start(f"{milestone}-{a.issue}", checkout, feature_brief(a.issue, milestone, address, a.context),
              folder / f"brief-{a.issue}.md", a.model)
        return
    socket = flowy_leader.agterm_env("AGTERM_SOCKET")[0]
    name = f"{milestone}-leader"
    old = named_sessions(socket, name)
    if old and not a.handover:
        raise flowy_leader.LeaderError(f"{name} runs already (one leader per milestone): pass --handover to replace it")
    previous = ", ".join(s["id"] for s in old) if a.handover else ""
    start(name, checkout, leader_brief(milestone, a.title, checkout, str(folder / "notes.md"), previous),
          folder / "brief-leader.md", a.model)


def main(argv=None):
    try:
        run(parse(argv))
    except (flowy_leader.LeaderError, OSError, ValueError, subprocess.TimeoutExpired) as err:
        print(f"flowy-leader-start: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
