"""The away plan of `flowy lead`: scope, build, proposal, required checks, confirm, verify (stubs; task 2 of 873)."""
from pathlib import Path


class PlanError(Exception):
    pass


class ConfirmError(Exception):
    pass


def build(ws_dir, scope, opts, deps) -> dict:
    return {"run": "", "issues": [], "leader_model": ""}


def required_checks(gh, repo, base, configured) -> list:
    return []


def warnings(settings) -> list:
    return []


def apply_proposal(plan, text) -> list:
    return []


def leader_model(plan, stored=None, flag=None) -> str:
    return ""


def record_path(ws_name, run) -> Path:
    return Path("")


def confirm(ws_dir, run, out, ask, env=None, deps=None):
    return None


def verify(ws_dir, run):
    return {}, {}
