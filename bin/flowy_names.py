"""Names of agterm sessions: <feature>#<role>."""
import os
import re
import subprocess

ROLES = ("planner", "orchestrator")


def session_name(feature, role):
    return re.sub(r"[^A-Za-z0-9._# -]", "-", f"{feature}#{role}")


def rename_current(name, env=None, run=None):
    """Rename this agterm session; False when not in agterm, in a headless run, or on any failure."""
    env = os.environ if env is None else env
    run = subprocess.run if run is None else run
    sid = env.get("AGTERM_SESSION_ID")
    if not sid or "FLOWY_AUTOMATION_RUN" in env:
        return False
    argv = ["agtermctl", "session", "rename", name, "--target", sid]
    if env.get("AGTERM_WINDOW_ID"):
        argv += ["--window", env["AGTERM_WINDOW_ID"]]
    if env.get("AGTERM_SOCKET"):
        argv += ["--socket", env["AGTERM_SOCKET"]]
    try:
        return run(argv, capture_output=True, text=True, errors="replace", timeout=10, env=dict(env)).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
