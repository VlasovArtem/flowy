import os

# the suite sends no notifications and acts on no agterm session; tests of them set what they need
# it also must not write into the task folder of the run that validates it
os.environ["FLOWY_NOTIFY"] = "off"
os.environ["FLOWY_WAKE"] = "off"  # no test starts a real coordinator by waking it (#990); tests of wake set FLOWY_WAKE=on
# no test starts a real coordinator by waking it (#990); tests of wake set FLOWY_WAKE=on
os.environ["FLOWY_WAKE"] = "off"
for _var in ("AGTERM_SESSION_ID", "AGTERM_PANE_ID", "AGTERM_WINDOW_ID", "FLOWY_RESULT",
             "FLOWY_TASK_DIR", "FLOWY_STEP", "FLOWY_SPAWN"):
    os.environ.pop(_var, None)

from tests import launch_shim  # noqa: E402,F401 - scripts start through their interpreter (ADR 0070)
from tests import no_workspaces  # noqa: E402,F401 - a checkout's own workspaces stay out of the tests
