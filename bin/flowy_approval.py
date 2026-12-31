"""AI plan approval checks (ADR 0073): the approver, grant, author, plan hash and round checks of `flowy-state approve`."""
import hashlib
import os
import pathlib
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flowy_away  # noqa: E402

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
    return True  # task 4 reads the cost of the session


def round_costs_missing(fdir, st) -> list:
    pa = st.get("plan_approval") or {}
    sessions = pa.get("review_sessions") or []
    return [s for s in sessions if not round_cost_recorded(fdir, s)]


def round_limit(fdir) -> int:
    return 2  # task 4 reads planning.approval_rounds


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


def ai_approve_refusal(fdir, st, by, token=None, sha=None, session=None, current=None):
    """Why an AI approval (or a model's rejection) is refused, or None."""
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
        return None
    if failed_rounds(st) >= round_limit(fdir):
        return "the review round limit failed: the developer approves"
    if not token:
        return "no token: --token is required"
    rnd = next((r for r in rounds if r.get("status") == "open"), None)
    if rnd is None:
        return "no open review round"
    if hashlib.sha256(token.encode()).hexdigest() != rnd.get("token_hash"):
        return "the token is not the one of the open review round"
    if rnd.get("sha") != current:
        return "the plan files changed since the reviewed revision"
    return None
