"""The event envelope and the event log of a feature (<F>/events.jsonl), used by flowy-state."""

TYPES = ()
REQUIRED = ()


class EventError(Exception):
    def __init__(self, field, problem, fix):
        super().__init__(f"{field}: {problem}; {fix}")
        self.field, self.problem, self.fix = field, problem, fix


def _missing():
    return EventError("event", "not implemented", "implement flowy_events")


def validate(event, feature, parse_pr, github_repo):
    raise _missing()


def payload_key(event):
    return None


def read_events(fdir):
    return []


def append(fdir, event):
    raise _missing()


def status_of(event, state, resolve_revision):
    return "", ""


def legacy_rows(fdir, state, events):
    return []
