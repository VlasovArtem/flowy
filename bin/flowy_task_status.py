"""The agterm status, info text and OSC 9;4 progress bar of a task page (AC-3, AC-15, AC-23).

Calls `agtermctl session status|info --target $AGTERM_SESSION_ID` (5 s timeout each) and writes the terminal progress
escape to the tty, never stdout. The only file it writes is one error line in `tasks/<n>/.run/tick.log` when a call
fails or times out; it calls no `flowy-msg`. Without AGTERM_SESSION_ID no call is made."""
import os
import pathlib
import re
import subprocess
import time

import flowy_task_view as tv

NEED_CHARS = 80
RESEND = 5.0  # the terminal expires the bar after 15 s
BEL = "\x07"
ACCEPTED = ("idle", "active", "completed", "blocked")  # `agtermctl session status <state>` before its help is read
GREEN = ("waiting", "done")
KNOWN = ("idle", "active", "completed", "waiting", "blocked", "done")


def _version(text):
    try:
        return tuple(int(p) for p in str(text).split(".")[:3])
    except ValueError:
        return ()


class Status:
    def __init__(self, fdir, n, tty_path="/dev/tty", env=os.environ, timeout=5):
        self.fdir, self.n = pathlib.Path(fdir), int(n)
        self.tty_path, self.env, self.timeout = tty_path, env, timeout
        self.sid = env.get("AGTERM_SESSION_ID") or ""
        self.sent = {}  # "status"/"info" -> the value agterm has
        self.bar = None  # (percent or None, time) of the last escape
        self.bar_written = False
        self.bar_ok = True  # False once the escape could not be written to the tty
        self.timed_out = False
        self.accepted = None  # the states `agtermctl session status --help` lists, asked once

    # -- data
    def blocked(self, view):
        flow = tv.active_flow(view) or {}
        return flow.get("step") in ("blocked", "failed") or tv.open_need(view) is not None

    def progress_text(self, view):
        p = tv.progress(view)
        return f"{p[0]}/{p[1]}" if p else tv.PLACEHOLDER

    def info_text(self, view):
        need = tv.open_need(view)
        if self.blocked(view) and need:
            return f"{need.get('id')}: {str(need.get('text', ''))[:NEED_CHARS]}"
        h = tv.header(view)
        text = f"{h['stage']} · attempt {h['attempt']} · {tv.elapsed(view)}"
        if not (self.escape_ok() and self.bar_ok) and tv.progress(view):  # no bar: the progress is only in the text
            text += f" · {self.progress_text(view)}"
        return text

    # -- agterm
    def log(self, text):
        path = self.fdir / "tasks" / str(self.n) / ".run" / "tick.log"
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} flowy-task-view: {text}\n")
        except OSError:
            pass

    def call(self, *args, quiet=False):
        """True when agtermctl accepted the call; a failure or timeout gives one tick.log line (unless quiet)."""
        log = (lambda text: None) if quiet else self.log
        self.timed_out = False
        cmd = ["agtermctl", "session", *args, "--target", self.sid]
        what = "session " + " ".join(args[:1])
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout, env=dict(self.env),
                               stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            self.timed_out = True
            self.log(f"agtermctl {what} timed out after {self.timeout}s")
            return False
        except OSError as e:
            log(f"agtermctl {what} failed: {e}")
            return False
        if r.returncode != 0:
            err = (r.stderr or r.stdout or "").strip().splitlines()
            log(f"agtermctl {what} failed ({r.returncode}){': ' + err[0] if err else ''}")
            return False
        return True

    # -- progress bar
    def escape_ok(self):
        program = self.env.get("TERM_PROGRAM")
        if program == "agterm":
            return True
        return program == "ghostty" and _version(self.env.get("TERM_PROGRAM_VERSION", "")) >= (1, 2, 0)

    def write_tty(self, text):
        try:
            with open(self.tty_path, "a", encoding="utf-8") as tty:
                tty.write(text)
                tty.flush()
        except OSError:
            return False
        return True

    def bar_update(self, view):
        p = tv.progress(view)
        if not p or not self.escape_ok():
            return
        pct = p[0] * 100 // p[1]
        now = time.monotonic()
        if self.bar and self.bar[0] == pct and now - self.bar[1] < RESEND:
            return
        text = f"\x1b]9;4;1;{pct}{BEL}" if pct >= 1 else f"\x1b]9;4;3{BEL}"
        self.bar_ok = self.write_tty(text)
        if self.bar_ok:
            self.bar, self.bar_written = (pct, now), True

    # -- API
    def states(self):
        """The states `agtermctl session status` accepts, from its help (asked once); all known states when unreadable."""
        if self.accepted is None:
            self.accepted = KNOWN  # help unreadable: try the state, a refusal drops it
            try:
                r = subprocess.run(["agtermctl", "session", "status", "--help"], capture_output=True, text=True,
                                   timeout=self.timeout, env=dict(self.env), stdin=subprocess.DEVNULL)
                text = (r.stdout or "") + (r.stderr or "")
                found = tuple(w for w in KNOWN if re.search(rf"\b{w}\b", text))
                if r.returncode == 0 and found:
                    self.accepted = found
            except (subprocess.TimeoutExpired, OSError):
                pass
        return self.accepted

    def send_status(self, state):
        """Send the lifecycle state. A green state (waiting, done) falls back to `completed`, any other to `active`, when
        agtermctl does not know it. A transient failure (timeout) keeps the wanted state for the next refresh; a refusal
        drops it for good."""
        green = state in GREEN
        fallback = "completed" if green else "active"
        if state not in ACCEPTED and state not in self.states():  # the help is read for waiting/done only
            state = fallback
        if self.sent.get("status") == state:
            return
        if self.call("status", state, quiet=state != fallback):
            self.sent["status"] = state
        elif state != fallback:
            if not self.timed_out:  # refused: this agtermctl does not know the state
                self.accepted = tuple(s for s in self.states() if s != state)
            if self.sent.get("status") != fallback and self.call("status", fallback):
                self.sent["status"] = fallback

    def update(self, view):
        self.bar_update(view)
        if self.sid:
            self.send_status(tv.lifecycle(view))
            info = self.info_text(view)
            if self.sent.get("info") != info and self.call("info", info):
                self.sent["info"] = info

    def clear(self):
        if self.bar_written and self.escape_ok():
            self.write_tty(f"\x1b]9;4;0{BEL}")
        self.bar = None
        if self.sid:
            self.call("info", "--clear")
            self.call("status", "idle")
        self.sent.clear()
