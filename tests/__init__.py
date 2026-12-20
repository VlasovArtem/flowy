import os

# the suite sends no notifications and acts on no agterm session; tests of them set what they need
os.environ["FLOWY_NOTIFY"] = "off"
for _var in ("AGTERM_SESSION_ID", "AGTERM_PANE_ID", "AGTERM_WINDOW_ID", "FLOWY_RESULT"):
    os.environ.pop(_var, None)
