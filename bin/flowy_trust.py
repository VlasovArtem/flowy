"""Trust policy for PR comments (ADR 0026): settings, task lookup, author rules and the audit log.

Stdlib only; no GitHub call and no output of its own. Error texts are safe to print.
"""
import re
from collections import namedtuple

import flowy_github

Settings = namedtuple("Settings", "mode network trusted")
Place = namedtuple("Place", "workspace ws_dir feature task trust_dir")

SOURCE_KEYS = ("kind", "id", "author", "revision")
MARKER_RE = re.compile(r"^<!-- flowy-reply [0-9]+(,[0-9]+)* -->$")


class TrustError(Exception):
    """Invalid settings, folder or record. The text is safe to print."""


def _todo(*_args, **_kwargs):
    raise TrustError("not implemented")


def problems(cfg):
    return []


def load_settings(cfg):
    _todo()


def locate(task_dir):
    _todo()


def workspace_config(name):
    _todo()


def answered_ids(body):
    return []


def marker(ids):
    return ""


def judge(comment, pr_owner_id, acting_id, trusted):
    return ("deny", "not-implemented")


def audit_record(**fields):
    _todo()


def append_audit(trust_dir, records):
    _todo()


def ensure_trust_dir(trust_dir):
    _todo()


def write_private(path, text):
    _todo()


def session_fields():
    return {}
