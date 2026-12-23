"""The agterm status of a task page: `agtermctl session status|info` and the OSC 9;4 progress bar.

The only file this module writes is one error line in tasks/<n>/.run/tick.log when an agtermctl call fails."""
import os


class Status:
    """Stub: no call, no escape."""

    def __init__(self, fdir, n, tty_path="/dev/tty", env=os.environ, timeout=5):
        self.fdir, self.n, self.tty_path, self.env, self.timeout = fdir, n, tty_path, env, timeout

    def progress_text(self, view):
        """`n/m` of the flow's progress, `-` when unknown."""
        return ""

    def update(self, view):
        """Send status, info and the progress escape for this view."""
        raise NotImplementedError("Status.update")

    def clear(self):
        """Clear the progress bar, the info text and the status."""
        raise NotImplementedError("Status.clear")
