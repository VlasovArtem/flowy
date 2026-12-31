"""GitHub label and comment helper for the plan approval (ADR 0073). Never writes state.json."""
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flowy_config  # noqa: E402
import flowy_github  # noqa: E402

GH_TIMEOUT = 30
GH = "gh"


def _gh(argv, env, body=None):
    """(ok, stdout, first line of stderr) of one `gh` call."""
    try:
        r = subprocess.run([GH, *argv], env=env, input=body, capture_output=True, text=True, timeout=GH_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, "", f"gh timed out after {GH_TIMEOUT}s"
    except OSError as e:
        return False, "", str(e)
    err = (r.stderr or "").strip().splitlines()
    return r.returncode == 0, r.stdout or "", err[0] if err else f"gh exit {r.returncode}"


def _target(st):
    issue = st.get("issue")
    if isinstance(issue, int) and not isinstance(issue, bool) and issue > 0:
        return issue
    m = re.fullmatch(r"#?(\d+)", str(st.get("ticket") or ""))
    return int(m.group(1)) if m and int(m.group(1)) > 0 else None


def github_tracker(fdir):
    """False only when the workspace answered and has no `github` tracker (Jira only, or `trackers: []`); an unanswered lookup is True."""
    try:
        ws = flowy_config.feature_workspace(fdir)[0]
    except flowy_config.ConfigError:
        return True
    rc, out = flowy_github.flowy_ws_get(ws, "trackers[].type")
    if rc != 0:
        return True
    return "github" in out.split()


def apply_label(fdir, st, label, comment=None, tries=3, sleep=time.sleep):
    """Add `label` (and `comment`) to the issue of the feature; (ok, message). Retries; state.json is never written."""
    n = _target(st)
    if n is None:
        return True, "no issue to label"
    try:
        ws = flowy_config.feature_workspace(fdir)[0]
    except flowy_config.ConfigError as e:
        return False, str(e)
    repo = st.get("github_repo")
    if not repo:
        rc, out = flowy_github.flowy_ws_get(ws, "github.repo")
        repo = out if rc == 0 else None
    if not repo:
        return True, "no github repo"
    try:
        env = flowy_github.token_env(ws)
    except flowy_github.TokenError as e:
        return False, str(e)
    err = ""
    for i in range(tries):
        edit = ["issue", "edit", str(n), "--repo", repo, "--add-label", label]
        ok, _, err = _gh(edit, env)
        if not ok and "not found" in err:
            ok, _, err = _gh(["label", "create", label, "--repo", repo], env)
            if ok:
                ok, _, err = _gh(edit, env)
        if ok and comment:
            ok, _, err = _gh(["issue", "comment", str(n), "--repo", repo, "--body-file", "-"], env, comment)
        if ok:
            return True, "ok"
        print(f"flowy-labels: {label}: {err}", file=sys.stderr)
        if i + 1 < tries:
            sleep(2 ** i)
    return False, err
