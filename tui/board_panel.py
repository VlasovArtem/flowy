"""`flowy panel`: what waits on the developer and what runs now, over all workspaces, as one JSON object.

For small displays such as the agterm sidebar (cookbook/agterm/usage-panel). Read-only, no model calls, no
Textual. It uses the board's own model, so it lists the same Inbox items as the board."""
from __future__ import annotations

import json
import pathlib
import sys
import time
from datetime import timedelta

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import agterm  # noqa: E402
import board_model as model  # noqa: E402

WORKING_STAGES = ("implementation", "ai-review", "pr-review", "testing")
RECENT = timedelta(hours=24)
TEXT_LIMIT = 200


def epoch(value) -> int | None:
    ts = model.parse_time(value)
    return int(ts.timestamp()) if ts else None


def session(sid: str | None, live: dict[str, dict]) -> dict | None:
    """The {id, window} to select for a session, None when it is not live."""
    info = agterm.live_info(sid, live) if sid else None
    return {"id": info["id"], "window": info.get("window")} if agterm.is_live(info) else None


def first_session(sids, live: dict[str, dict]) -> dict | None:
    return next((s for s in (session(sid, live) for sid in sids) if s), None)


def waiting_entry(item: dict, live: dict[str, dict]) -> dict:
    st, need, k = item["st"], item["need"], item["task"]
    task = (st.get("tasks") or {}).get(str(k)) or {}
    text = (need or {}).get("text") or task.get("note") or task.get("title") or ""
    return {"workspace": st["_ws"], "feature": st["feature"], "task": k,
            "kind": item["kind"] if need else task.get("stage"),
            "text": " ".join(str(text).split())[:TEXT_LIMIT], "since": epoch(item["since"]),
            "session": first_session((model.asker(item), model.orchestrator_session(st)), live)}


def running_entry(st: dict, live: dict[str, dict], now: float) -> dict | None:
    """The feature's line, None when nothing works on it: no live session and no update in the last day."""
    tasks = {k: t for k, t in (st.get("tasks") or {}).items() if model.task_group(t) != "hidden"}
    working = [k for k in sorted(tasks, key=model.task_order) if tasks[k].get("stage") in WORKING_STAGES]
    group = model.feature_group(st)
    if group != "processing" and not (group == "blocked" and working):
        return None
    sess = first_session([tasks[k].get("session") for k in working] + [model.orchestrator_session(st)], live)
    updated = epoch(st.get("updated"))
    if not sess and (updated is None or now - updated > RECENT.total_seconds()):
        return None
    return {"workspace": st["_ws"], "feature": st["feature"], "stage": model.LABEL.get(st.get("stage"), "?"),
            "merged": sum(model.task_group(t) == "merged" for t in tasks.values()), "total": len(tasks),
            "tasks": [{"task": k, "title": str(tasks[k].get("title") or ""), "stage": model.LABEL[tasks[k]["stage"]],
                       "started": epoch((tasks[k].get("run") or {}).get("started"))} for k in working],
            "updated": updated, "session": sess}


def panel(features: list[dict], live: dict[str, dict], complete: bool, now: float) -> dict:
    waiting = [waiting_entry(i, live) for i in model.inbox_items(features, live, complete)
               if not (i["need"] and i["need"].get("answer"))]  # an answered need waits on its asker
    waiting.sort(key=lambda w: w["since"] or 0)
    running, idle = [], 0
    for st in features:
        entry = running_entry(st, live, now)
        if entry:
            running.append(entry)
        elif model.feature_group(st) == "processing":
            idle += 1
    running.sort(key=lambda r: -(r["updated"] or 0))
    return {"at": int(now), "waiting": waiting, "running": running, "idle": idle}


def main() -> int:
    if len(sys.argv) > 1:
        print("usage: flowy panel    (prints JSON)", file=sys.stderr)
        return 0 if sys.argv[1] in ("-h", "--help") else 2
    live, complete = agterm.live_snapshot()
    print(json.dumps(panel(model.load_features(), live, complete, time.time())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
