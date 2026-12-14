"""The scope of a task: the paths in the Files table of its 0_plan.md (ADR 0019)."""


def parse_scope(plan_text):
    """(rows, errors): rows maps path -> kind (lower case); each error quotes the refused cell."""
    raise NotImplementedError("parse_scope")
