"""Start a stopped coordinator for a coordinator feature that still has work (ADR 0057, ADR 0079).

Stub: the code is written by the task; `wake` starts nothing yet."""
import fcntl
import os

EVERY = 60
MARKER = ".run/coordinator-wake"


def wake(fdir, state=None, every=None, start=None, now=None):
    """True when a coordinator was started. Not implemented: always False."""
    return False


def lock_held(fdir):
    """True when a coordinator holds the lock of the feature."""
    fd = os.open(os.path.join(fdir, "coordinator.lock"), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False
