#!/usr/bin/env python3
"""Watcher of a team leader (docs/leader.md). Prints one line only when something needs the leader: a red,
conflicting, merged or closed PR, a green PR into the base branch, an open need, a session blocked over 10 minutes
or gone, leader mail. It reads and acks the mail of the pane it runs in.

flowy-leader-watch.py --milestone M [--checkout DIR] [--seen FILE] [--once]
(run it with `python3 -u` inside a Monitor)"""
import argparse
import glob
import json
import os
import pathlib
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import flowy_leader  # noqa: E402

BAD = ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE")
INTERVAL = 45


class Watcher:
    """`seen` is what was reported last, kept between runs; `run` returns a command's stdout or None."""

    def __init__(self, milestone, base, seen, run, out=None):
        self.milestone, self.base, self.seen, self.run = milestone, base, seen, run
        self.out = out or (lambda line: print(line, flush=True))

    def emit(self, key, value, line, quiet=False):
        if self.seen.get(key) != value:
            self.seen[key] = value
            if not quiet:
                self.out(line)

    def prs(self, output):
        if output is None:
            return
        now = set()
        for p in json.loads(output):
            checks = p.get("statusCheckRollup") or []
            res = [(c.get("conclusion") or c.get("state") or "").upper() for c in checks]
            bad = [c.get("name") or c.get("context") or "?" for c, r in zip(checks, res) if r in BAD]
            done = checks and all(r and r not in ("PENDING", "EXPECTED") for r in res)
            state = "RED " + ",".join(bad) if bad else "green" if done else "pending"
            if p["mergeable"] == "CONFLICTING":
                state += " CONFLICT"
            key = f"pr{p['number']}"
            now.add(key)
            quiet = state == "pending" or (state == "green" and (p["baseRefName"] != self.base or p["isDraft"]))
            self.emit(key, state, f"PR #{p['number']} ({p['baseRefName']}) {p['title'][:60]}: {state} "
                                  f"{p['headRefOid'][:7]}", quiet)
        for key in [k for k in self.seen if k.startswith("pr") and k not in now and self.seen[k] != "done"]:
            view = self.run("gh", "pr", "view", key[2:], "--json", "state,baseRefName", "-q",
                            '.state+" into "+.baseRefName')
            if view and not view.startswith("OPEN"):
                self.seen[key] = "done"
                self.out(f"PR #{key[2:]}: {view.strip()}")

    def needs(self, features):
        for name, mtime, st in features:
            if time.time() - mtime > 172800 or st.get("stage") in ("released", "closed"):
                continue
            for q in st.get("needs") or []:
                if q.get("answer"):
                    continue
                try:
                    age = (datetime.now() - datetime.fromisoformat(q["since"])).total_seconds() / 60
                except Exception:
                    age = 99
                if q.get("kind") == "plan-review" or age > 10:
                    self.emit(f"n:{name}:{q['id']}:{q.get('since')}", 1,
                              f"NEED {name} {q['id']} ({age:.0f}m) {q.get('kind')}: {str(q.get('text'))[:200]}")

    def tree(self, output, features):
        if output is None:
            return
        prefix, seen = self.milestone + "-", self.seen
        open_ = {n.split("_")[0]: st for n, _, st in features if st.get("stage") not in ("released", "closed")}
        over = {n.split("_")[0] for n, _, st in features
                if st.get("stage") in ("release-ready", "released", "closed")}
        orch = {(st.get("orchestrator") or {}).get("session"): "orch-" + i for i, st in open_.items()}
        every, live = set(), {}
        for x in flowy_leader.sessions(json.loads(output)):
            if "realized" not in x:
                continue
            name = str(x["name"])
            every.add(x["id"])
            if name != prefix + "leader" and (name.startswith(prefix) or x["id"] in orch
                                              or "#" in name and name.split("_")[0] in open_):
                live[x["id"]] = (orch.get(x["id"], name), x.get("status") or "idle")
        for sid, (name, status) in live.items():
            if name.startswith(prefix):
                num = name[len(prefix):]
            else:
                num = name[len("orch-"):] if name.startswith("orch-") else name.split("_")[0]
            since = seen.get("b:" + sid)
            if status != "blocked":
                seen.pop("b:" + sid, None)
            elif since is None:
                seen["b:" + sid] = time.time()
            elif since and time.time() - since > 600:
                seen["b:" + sid] = 0
                self.out(f"SESSION {name} {sid[:8]}: blocked over 10 min")
            seen["s:" + sid] = [name, num]
        for key in [k for k in seen if k.startswith("s:") and k[2:] not in every]:
            value = seen.pop(key)
            seen.pop("b:" + key[2:], None)
            if not isinstance(value, list):
                continue
            name, num = value
            current = ((open_.get(num) or {}).get("orchestrator") or {}).get("session")
            if num not in over and not (current and current != key[2:] and current in every):
                self.out(f"SESSION {name} {key[2:10]}: gone")

    def mail(self, output):
        if output and output.strip() and "no messages" not in output.lower():
            self.out("MAIL " + " ".join(output.split())[:600])


def features(folder):
    for path in glob.glob(os.path.join(glob.escape(str(folder)), "*", "state.json")):
        try:
            with open(path) as handle:
                yield os.path.basename(os.path.dirname(path)), os.path.getmtime(path), json.load(handle)
        except (OSError, ValueError):
            pass


def runner(checkout):
    def run(*argv):
        try:
            p = subprocess.run(argv, cwd=checkout, capture_output=True, text=True, timeout=40)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return p.stdout if p.returncode == 0 else None
    return run


def one_pass(watcher, folder, socket):
    with ThreadPoolExecutor(3) as ex:
        prs = ex.submit(watcher.run, "gh", "pr", "list", "--json",
                        "number,title,baseRefName,headRefOid,mergeable,isDraft,statusCheckRollup")
        tree = ex.submit(watcher.run, "agtermctl", "tree", "--socket", socket, "--json")
        mail = ex.submit(watcher.run, "agtermctl", "msg", "read", "--ack", "--socket", socket)
    found = list(features(folder))
    watcher.prs(prs.result())
    watcher.tree(tree.result(), found)
    watcher.mail(mail.result())
    watcher.needs(found)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="flowy-leader-watch", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--milestone", required=True)
    parser.add_argument("--checkout", default=".")
    parser.add_argument("--seen", help="state file (default: <workspace>/leader/<milestone>/.run/seen.json)")
    parser.add_argument("--once", action="store_true")
    a = parser.parse_args(argv)
    try:
        milestone = flowy_leader.label(a.milestone)
        checkout = str(pathlib.Path(a.checkout).resolve())
        socket = flowy_leader.agterm_env("AGTERM_SOCKET")[0]
        folder = flowy_leader.ws_value(checkout, "features")
        try:
            base = flowy_leader.ws_value(checkout, "git.base")
        except flowy_leader.LeaderError:
            base = "main"
        seen_file = pathlib.Path(a.seen) if a.seen else flowy_leader.leader_dir(checkout, milestone) / "seen.json"
    except (flowy_leader.LeaderError, OSError) as err:
        print(f"flowy-leader-watch: {err}", file=sys.stderr)
        return 1
    try:
        seen = json.loads(seen_file.read_text())
    except (OSError, ValueError):
        seen = {}
    watcher = Watcher(milestone, base, seen, runner(checkout))
    while True:
        one_pass(watcher, folder, socket)
        seen_file.write_text(json.dumps(watcher.seen))
        if a.once:
            return 0
        time.sleep(INTERVAL)


if __name__ == "__main__":
    sys.exit(main())
