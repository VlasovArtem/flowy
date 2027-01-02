#!/usr/bin/env python3
"""flowy lead: short leader and advisor sessions that answer plain task questions (task 8 of 873)."""
MARK = "FLOWY-LEAD-ANSWER"
CONTEXT_LIMIT = 100_000


def plain_question(fdir, state, need):
    return False


def brief(fdir, state, need, event, rules_path):
    return ""


def parse(text):
    return None


def mark(answer, cite, by):
    return ""


def context_tokens(path):
    return None


def ask(ctx, issue, need):
    return {"ok": False, "developer": "not implemented"}
