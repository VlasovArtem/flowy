"""AI plan approval checks (ADR 0073): the approver, grant, author, plan hash and round checks of `flowy-state approve`."""
import glob
import hashlib
import json
import os
import pathlib
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flowy_away  # noqa: E402
import flowy_config  # noqa: E402
import flowy_route  # noqa: E402

OPEN_REVIEW = "plan review is open: no todo task starts until an approval is recorded"


def plan_sha(fdir) -> str:
    """sha256 over the plan files: specs, plan, task plans and ADRs of the feature, by sorted relative path."""
    root = pathlib.Path(fdir)
    files = {"0_specs.md": root / "0_specs.md", "1_plan.md": root / "1_plan.md"}
    for pattern in ("tasks/*/0_plan.md", "adr/*.md"):
        for p in root.glob(pattern):
            files[p.relative_to(root).as_posix()] = p
    h = hashlib.sha256()
    for rel in sorted(files):
        p = files[rel]
        if p.is_file():
            h.update(rel.encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def round_cost_recorded(fdir, session) -> bool:
    """True when a cost snapshot of the session (`cost/<session>.json` or `cost/<session>.<step>.json`) is a valid snapshot of the session (same contract as the budget readers, with a usd amount)."""
    if not isinstance(session, str) or not session or "/" in session or session.startswith("."):
        return False
    root = pathlib.Path(fdir) / "cost"
    for p in [root / f"{session}.json", *sorted(root.glob(glob.escape(session) + ".*.json"))]:
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(s, dict) and isinstance(s.get("step", ""), str) and s.get("session_id") == session \
                    and isinstance(s.get("models"), dict) and any(
                        isinstance(m, dict) and isinstance(m.get("usd"), (int, float)) and not isinstance(m.get("usd"), bool)
                        for m in s["models"].values()):
                return True
        except (OSError, ValueError):
            continue
    return False


def round_costs_missing(fdir, st) -> list:
    pa = st.get("plan_approval") or {}
    sessions = pa.get("review_sessions") or []
    return [s for s in sessions if not round_cost_recorded(fdir, s)]


def _scan_limit(ws_dir):
    """`planning.approval_rounds` of the workspace flowy.yaml by a line scan (no yq); None when not found."""
    try:
        lines = (pathlib.Path(ws_dir) / "flowy.yaml").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    inside = False
    for line in lines:
        if re.match(r"planning:\s*(#.*)?$", line):
            inside = True
        elif line and not line[0].isspace() and not line.startswith("#"):
            inside = False
        elif inside:
            m = re.match(r"\s+approval_rounds:\s*(\d+)\s*(#.*)?$", line)
            if m and int(m.group(1)) >= 1:
                return int(m.group(1))
    return None


def _text(path) -> str:
    try:
        return pathlib.Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""


def round_limit(fdir) -> int:
    """planning.approval_rounds of the workspace of the feature (default 2)."""
    try:
        ws_dir = flowy_config.feature_workspace(fdir)[1]
    except flowy_config.ConfigError:
        return 2
    if ws_dir is None:
        return 2
    scanned = _scan_limit(ws_dir)
    if scanned:  # the workspace value wins over the global one: no yq needed
        return scanned
    try:
        texts = [pathlib.Path(ws_dir, "flowy.yaml"), flowy_config.global_path()]
        if not any("approval_rounds" in _text(t) for t in texts):
            return 2  # set nowhere
    except Exception:
        pass
    try:
        return flowy_config.get("planning.approval_rounds", ws_dir)
    except flowy_config.ConfigError:
        return 2
    except Exception:  # yq cannot run here: read the one key from the file
        return _scan_limit(ws_dir) or 2


def failed_rounds(st) -> int:
    rounds = (st.get("away_review") or {}).get("rounds") or []
    return sum(1 for r in rounds if r.get("status") in ("rejected", "failed"))


def away_refusal(fdir, st):
    """Why no todo task may start now (an open review, an approval round without a recorded cost), or None."""
    if (st.get("away_review") or {}).get("open"):
        return OPEN_REVIEW
    missing = round_costs_missing(fdir, st)
    if missing:
        return f"plan review round cost not recorded for session {missing[0]}"
    return None


def _open_need(st):
    return next((n for n in st.get("needs") or [] if n.get("id") == "approve-plan"), None)


def ai_approve_refusal(fdir, st, by, token=None, sha=None, session=None, current=None, token_hash=None, reject=False, out=None):
    """Why an AI approval (or a model's rejection) is refused, or None. `out` (a dict) gets the route and rules of the passing check."""
    if not by or not by.strip():
        return "no approver name: --by is required"
    if by != by.strip():
        return "the approver name has leading or trailing whitespace"
    if by == "developer":
        return "an AI approval is never recorded as developer: the developer answers the need"
    real = pathlib.Path(os.path.realpath(fdir))
    ws = real.parent.parent
    ok, why = flowy_away.check("approve-plans", workspace_dir=ws)
    if not ok:
        return why
    g = flowy_away.active_grant()
    if g is None or str(real) != os.path.join(g["workspace"], "features", real.name):
        return "the grant belongs to another workspace"
    if not session:
        return "no session id: the approver session is not known"
    authors = st.get("plan_authors")
    if not authors or None in authors:
        return "no plan author session recorded: the developer approves"
    if session in authors:
        return "the session wrote the plan: an author cannot approve it"
    need = _open_need(st)
    if need is None:
        return "no open approve-plan need"
    if "answer" in need:
        return "the approve-plan need has an answer: left to the developer"
    current = current or plan_sha(fdir)
    rounds = (st.get("away_review") or {}).get("rounds") or []
    if by == "leader":
        if not g.get("leader") or g["leader"] != session:
            return "the session is not the leader named in the grant"
        if not sha or sha != current:
            return "the plan changed since the revision read (sha mismatch)"
        if failed_rounds(st) >= round_limit(fdir):
            return "the review round limit failed: the developer approves"
        return _route_refusal(fdir, g, by, out)
    if failed_rounds(st) >= round_limit(fdir):
        return "the review round limit failed: the developer approves"
    if not token and not token_hash:
        return "no token: --token is required"
    rnd = next((r for r in rounds if r.get("status") == "open"), None)
    if rnd is None:
        return "no open review round"
    if (token_hash or hashlib.sha256(token.encode()).hexdigest()) != rnd.get("token_hash"):
        return "the token is not the one of the open review round"
    if rnd.get("sha") != current:
        return "the plan files changed since the reviewed revision"
    if session != rnd.get("session"):
        return "the session is not the session of the open review round"
    if reject:
        return None
    return _route_refusal(fdir, g, by, out)


def _route_refusal(fdir, g, by, out):
    """Why the route of the plan forbids this approval (the leader needs `leader`, a model not `developer`), or None."""
    name, rules = flowy_route.route(fdir, g)
    if name == "developer" or (by == "leader" and name != "leader"):
        return f"the plan routes to {flowy_route.refusal_text(name, rules)}: " + (
            "the developer approves" if name == "developer" else "the leader may not approve it")
    if out is not None:
        out.update(route=name, rules=rules)
    return None


def ai_approver(st):
    """The name of the AI that approved the plan, or None (no approval, no name, or the developer)."""
    who = (st.get("plan_approval") or {}).get("approver")
    return who if isinstance(who, str) and who and who != "developer" else None


def marked_body(text, st):
    """`text` with the line naming the AI approver of the plan; unchanged without one."""
    who = ai_approver(st)
    if not who:
        return text
    line = f"Plan approved by {who}, not by a human"
    if any(x.strip() == line for x in text.splitlines()):
        return text
    return text.rstrip("\n") + "\n\n" + line


def plan_changed(fdir, st) -> bool:
    """True when the plan files differ from the revision stored with the approval."""
    stored = (st.get("plan_approval") or {}).get("plan_sha")
    return bool(stored) and plan_sha(fdir) != stored
