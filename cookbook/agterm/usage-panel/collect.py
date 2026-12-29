#!/usr/bin/env python3
"""Collect Claude, Codex and Gemini (agy) usage limits into data.js for the agterm sidebar panel.

Each CLI reports its own account's limits; no prompt is sent, so no quota is spent.
An agent that fails keeps its last good numbers, marked with the error.

With --flowy it writes flowy.js instead: what waits on the developer and what runs, from `flowy panel`.
"""
import fcntl
import json
import os
import re
import select
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
DATA = HERE / "data.js"
CACHE = HERE / "data.json"
FLOWY_DATA = HERE / "flowy.js"
FLOWY_CACHE = HERE / "flowy.json"
MIN_AGE = 20  # seconds; several windows can ask at once
TIMEOUT = 60
HOUR = 3600
WEEK = 7 * 24 * HOUR

# Without AGTERM_*/CLAUDE* the CLIs cannot touch the status of the session that started us.
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("AGTERM_", "AGT_", "CLAUDE"))}
ENV["PATH"] = f"{Path.home()}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"


def run(*cmd):
    p = subprocess.run(cmd, env=ENV, cwd=HERE, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=TIMEOUT)
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout).strip()[:200] or f"exit {p.returncode}")
    return json.loads(p.stdout)


def limit(used, reset, seconds, name=None):
    return {"name": name, "used": round(used, 1), "reset": reset, "seconds": seconds}


def claude_reset(text, now):
    """'Dec 31 at 2am (Europe/Berlin)' -> epoch; the year is not printed."""
    m = re.match(r"(\w{3}) (\d+)(?:,? (\d{4}))? at (\d+)(?::(\d+))?(am|pm) \((.+?)\)", text)
    if not m:
        return None
    mon, day, year, hour, minute, half, zone = m.groups()
    tz = ZoneInfo(zone)
    month = datetime.strptime(mon, "%b").month
    here = datetime.fromtimestamp(now, tz)
    when = datetime(int(year or here.year), month, int(day),
                    int(hour) % 12 + (12 if half == "pm" else 0), int(minute or 0), tzinfo=tz)
    if not year and when.timestamp() < now - 30 * 24 * HOUR:
        when = when.replace(year=here.year + 1)
    return int(when.timestamp())


def claude(now):
    return claude_limits(run("claude", "-p", "/usage", "--output-format", "json", "--no-session-persistence",
                             "--setting-sources", "", "--strict-mcp-config")["result"], now)


def claude_limits(text, now):
    short, week, extra = None, None, []
    for label, used, rest in re.findall(r"^Current (.+?): ([\d.]+)% used(.*)$", text, re.M):
        m = re.search(r"resets (.+)$", rest)
        reset = claude_reset(m[1], now) if m else None
        if label == "session":
            short = limit(float(used), reset, 5 * HOUR)
        elif label == "week (all models)":
            week = limit(float(used), reset, WEEK)
        elif label.startswith("week"):
            extra.append(limit(float(used), reset, WEEK, label[5:].strip("()")))
    if not week:
        raise RuntimeError("no weekly limit in claude /usage")
    return {"week": week, "short": short, "extra": extra}


def codex(now):
    p = subprocess.Popen(["codex", "app-server"], env=ENV, cwd=HERE, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        def send(msg):
            p.stdin.write(json.dumps(msg).encode() + b"\n")
            p.stdin.flush()

        send({"id": 1, "method": "initialize",
              "params": {"clientInfo": {"name": "usage-panel", "version": "1"}}})
        buf, end = b"", time.time() + TIMEOUT
        while True:
            if not select.select([p.stdout], [], [], max(0, end - time.time()))[0]:
                raise RuntimeError("codex app-server timed out")
            chunk = os.read(p.stdout.fileno(), 65536)
            if not chunk:
                raise RuntimeError("codex app-server closed")
            *lines, buf = (buf + chunk).split(b"\n")
            for msg in (json.loads(x) for x in lines if x.strip()):
                if msg.get("id") == 1:
                    send({"method": "initialized"})
                    send({"id": 2, "method": "account/rateLimits/read"})
                elif msg.get("id") == 2:
                    if "error" in msg:
                        raise RuntimeError(msg["error"].get("message", "codex error"))
                    return codex_limits(msg["result"]["rateLimits"])
    finally:
        p.kill()
        p.wait()


def codex_limits(r):
    out = {"week": None, "short": None, "extra": [], "plan": r.get("planType")}
    for w in (r.get("primary"), r.get("secondary")):
        if w:
            secs = (w.get("windowDurationMins") or 0) * 60
            out["week" if secs >= WEEK else "short"] = limit(w["usedPercent"], w.get("resetsAt"), secs)
    if not out["week"]:
        raise RuntimeError("no weekly limit from codex")
    return out


def agy(now):
    return agy_limits(run("agy", "usage", "--json")["command"]["data"]["groups"])


def agy_limits(groups):
    out = {"week": None, "short": None, "extra": []}
    for g in groups:
        for b in g["buckets"]:
            used = 100 * (1 - b.get("remaining_fraction", 0))
            reset = b.get("reset_time")
            reset = int(datetime.fromisoformat(reset).timestamp()) if reset else None
            weekly = b["window"] == "weekly"
            item = limit(used, reset, WEEK if weekly else 5 * HOUR)
            if g["name"].startswith("Gemini"):
                out["week" if weekly else "short"] = item
            elif weekly:
                out["extra"].append({**item, "name": g["name"].replace(" models", "")})
    if not out["week"]:
        raise RuntimeError("no weekly limit in agy usage")
    return out


def flowy():
    """The `flowy panel` report; a failure keeps the last one, marked with the error."""
    if os.environ.get("AGT_SOCKET"):
        ENV["AGTERM_SOCKET"] = os.environ["AGT_SOCKET"]  # the agterm that started this command
    cli = shutil.which("flowy", path=ENV["PATH"]) or str(Path.home() / "git/flowy/bin/flowy")
    try:
        report = {**run(cli, "panel"), "error": None}
    except Exception as e:
        report = {"at": None, "waiting": [], "running": [], "idle": 0, **read(FLOWY_CACHE),
                  "error": str(e)[:200] or type(e).__name__}
    write(FLOWY_CACHE, FLOWY_DATA, "flowyData", report)


def read(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def write(cache, script, callback, value):
    text = json.dumps(value)
    for path, body in ((cache, text), (script, f"window.{callback}({text});\n")):
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(body)
        tmp.replace(path)


def main():
    job, name = (flowy, ".flowy.lock") if "--flowy" in sys.argv else (collect, ".lock")
    with open(HERE / name, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        job()


def collect():
    old = read(CACHE)
    now = time.time()
    if now - old.get("at", 0) < MIN_AGE and "--force" not in sys.argv:
        return
    before = {a["id"]: a for a in old.get("agents", [])}

    def one(item):
        key, name, fn = item
        try:
            return {"id": key, "name": name, "at": int(now), "error": None, **fn(now)}
        except Exception as e:  # one broken CLI must not hide the others
            last = before.get(key, {"id": key, "name": name, "at": None, "week": None})
            return {**last, "name": name, "error": str(e)[:200] or type(e).__name__}

    with ThreadPoolExecutor() as pool:
        agents = list(pool.map(one, [("claude", "Claude", claude), ("codex", "Codex", codex), ("agy", "Gemini", agy)]))
    write(CACHE, DATA, "usageData", {"at": int(now), "agents": agents})


if __name__ == "__main__":
    main()
