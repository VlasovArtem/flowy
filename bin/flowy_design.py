"""The workspace `design` section: load, validate and read it (stdlib plus flowy_links)."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import flowy_links  # noqa: E402,F401


def load(ws_dir):
    raise NotImplementedError("flowy_design.load")


def enabled(section):
    raise NotImplementedError("flowy_design.enabled")


def screen_names(section):
    raise NotImplementedError("flowy_design.screen_names")


def max_score(section, screen):
    raise NotImplementedError("flowy_design.max_score")


def screens_of(front_matter):
    raise NotImplementedError("flowy_design.screens_of")


def problems(section):
    raise NotImplementedError("flowy_design.problems")
