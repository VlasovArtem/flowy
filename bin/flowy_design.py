"""The workspace `design` section: load, validate and read it (stdlib plus flowy_links)."""
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import flowy_links  # noqa: E402

TOP_KEYS = ("reference", "size", "paths", "max_score", "out", "screens")
REFERENCE_KEYS = ("html", "pngs")
SCREEN_KEYS = ("reference", "app", "size", "max_score")
SCREEN_REFERENCE_KEYS = ("select", "before", "png")
APP_KEYS = ("url", "html", "select", "before")
SIZE = re.compile(r"[1-9]\d*x[1-9]\d*")
SCREEN_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")


def load(ws_dir):
    path = pathlib.Path(ws_dir) / "flowy.yaml"
    if not path.is_file():
        return None
    return flowy_links.load_yaml_json(path).get("design")


def enabled(section):
    return isinstance(section, dict) and bool(section.get("reference"))


def screen_names(section):
    if isinstance(section, dict) and isinstance(section.get("screens"), dict):
        return list(section["screens"])
    return []


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def max_score(section, screen):
    if not isinstance(section, dict):
        return None
    screens = section.get("screens")
    one = screens.get(screen) if isinstance(screens, dict) else None
    if isinstance(one, dict) and one.get("max_score") is not None:
        value = one["max_score"]
    else:
        value = section.get("max_score")
    return value if _number(value) else None


def screens_of(front_matter):
    value = front_matter.get("screens") if isinstance(front_matter, dict) else None
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            text = text[1:]
        if text.endswith("]"):
            text = text[:-1]
        items = text.split(",")
    elif isinstance(value, list):
        items = value
    else:
        return []
    out = []
    for item in items:
        item = str(item).strip().strip("'\"").strip()
        if item and item != "none":
            out.append(item)
    return out


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _unknown(path, mapping, allowed, out):
    for key in mapping:
        if key not in allowed:
            out.append(f"{path}.{key}: unknown key")


def _strings(path, mapping, keys, out):
    for key in keys:
        if key in mapping and not _text(mapping[key]):
            out.append(f"{path}.{key}: must be a non-empty string")


def _size_problem(path, mapping, out):
    if "size" in mapping and not (isinstance(mapping["size"], str) and SIZE.fullmatch(mapping["size"])):
        out.append(f"{path}.size: must be WxH with positive integers")


def _score_problem(path, mapping, out):
    if "max_score" in mapping:
        value = mapping["max_score"]
        if not (_number(value) and 0 <= value <= 1):
            out.append(f"{path}.max_score: must be a number from 0 to 1")


def problems(section):
    if section is None:
        return []
    if not isinstance(section, dict):
        return ["design: must be a mapping"]
    out = []
    _unknown("design", section, TOP_KEYS, out)
    ref = section.get("reference")
    html = pngs = False
    if ref is None:
        out.append("design.reference: missing")
    elif not isinstance(ref, dict):
        out.append("design.reference: must be a mapping")
    else:
        _unknown("design.reference", ref, REFERENCE_KEYS, out)
        html, pngs = "html" in ref, "pngs" in ref
        if html == pngs:
            out.append("design.reference: set exactly one of html or pngs")
        _strings("design.reference", ref, REFERENCE_KEYS, out)
    _size_problem("design", section, out)
    _score_problem("design", section, out)
    if "paths" in section:
        paths = section["paths"]
        if not (isinstance(paths, list) and paths and all(_text(p) for p in paths)):
            out.append("design.paths: must be a list of globs")
    if "out" in section and not (_text(section["out"]) and "{screen}" in section["out"]):
        out.append("design.out: must be a path with {screen}")
    screens = section.get("screens")
    if not screens:
        out.append("design.screens: missing")
    elif not isinstance(screens, dict):
        out.append("design.screens: must be a mapping")
    else:
        for name, screen in screens.items():
            _screen_problems(section, str(name), screen, html, pngs, out)
    return out


def _screen_problems(section, name, screen, html, pngs, out):
    path = f"design.screens.{name}"
    if not SCREEN_NAME.fullmatch(name) or name == "all":
        out.append(f"{path}: invalid screen name")
        return
    if not isinstance(screen, dict):
        out.append(f"{path}: must be a mapping")
        return
    _unknown(path, screen, SCREEN_KEYS, out)
    _size_problem(path, screen, out)
    _score_problem(path, screen, out)
    needs_size = False
    ref = screen.get("reference")
    if ref is None:
        if not pngs:
            out.append(f"{path}.reference: missing")
    elif not isinstance(ref, dict):
        out.append(f"{path}.reference: must be a mapping")
    else:
        rpath = f"{path}.reference"
        _unknown(rpath, ref, SCREEN_REFERENCE_KEYS, out)
        _strings(rpath, ref, SCREEN_REFERENCE_KEYS, out)
        if ("select" in ref) == ("png" in ref):
            out.append(f"{rpath}: set exactly one of select or png")
        if "select" in ref:
            if pngs and not html:
                out.append(f"{rpath}.select: needs design.reference.html")
            elif html:
                needs_size = True
        if "before" in ref and "select" not in ref:
            out.append(f"{rpath}.before: needs select")
    app = screen.get("app")
    apath = f"{path}.app"
    if app is None:
        out.append(f"{apath}: missing")
    elif isinstance(app, str):
        if "{out}" not in app:
            out.append(f"{apath}: command must contain {{out}}")
    elif isinstance(app, dict):
        needs_size = True
        _unknown(apath, app, APP_KEYS, out)
        _strings(apath, app, APP_KEYS, out)
        if ("url" in app) == ("html" in app):
            out.append(f"{apath}: set exactly one of url or html")
        if "select" not in app:
            out.append(f"{apath}.select: missing")
    else:
        out.append(f"{apath}: must be a command or a mapping")
    if needs_size and "size" not in screen and "size" not in section:
        out.append(f"{path}.size: missing")
