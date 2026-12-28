"""flowy-visual: compare two screens as PNGs; set up the venv with Pillow and Playwright.

Pillow is imported inside functions only, so this module loads without it.
"""
import argparse
import importlib.util
import io
import math
import os
import subprocess
import sys
from pathlib import Path

TOLERANCE = 16
GAP = 8


class VisualError(Exception):
    """Printed as `flowy-visual: <message>` on stderr, exit 2."""


def venv_dir():
    return Path(os.environ.get("XDG_DATA_HOME") or "~/.local/share").expanduser() / "flowy" / "visual-venv"


def _max_score(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text}")
    if math.isnan(value) or not 0 <= value <= 1:
        raise argparse.ArgumentTypeError(f"must be a number from 0 to 1: {text}")
    return value


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"flowy-visual: {message}", file=sys.stderr)
        raise SystemExit(2)


def parse_args(argv):
    parser = _Parser(prog="flowy-visual")
    sub = parser.add_subparsers(dest="cmd", required=True)
    cmp_ = sub.add_parser("compare", help="compare two PNGs of the same size")
    cmp_.add_argument("reference")
    cmp_.add_argument("actual")
    cmp_.add_argument("--out", required=True, help="folder for side-by-side.png and diff.png")
    cmp_.add_argument("--name", help="screen name (default: the reference file name)")
    cmp_.add_argument("--max", type=_max_score, default=None, help="highest passing score")
    sub.add_parser("setup", help="make the venv with Pillow, Playwright and Chromium")
    return parser.parse_args(argv)


def screen_name(reference, name):
    if name:
        return name
    base = os.path.basename(str(reference))
    return base[:-4] if base.lower().endswith(".png") else base


def score_line(screen, score):
    return f"{screen} diff={score:.3f}"


def verdict(score, max_score):
    return 1 if max_score is not None and score > max_score else 0


def single_colour(extrema):
    return all(lo == hi for lo, hi in extrema)


def _has(module):
    return importlib.util.find_spec(module) is not None


def ensure_modules(modules, argv, script):
    missing = [m for m in modules if not _has(m)]
    if not missing:
        return
    python = venv_dir() / "bin" / "python"
    if (os.environ.get("FLOWY_VISUAL_REEXEC") != "1" and sys.executable != str(python) and python.is_file()):
        code = "; ".join(f"import {m}" for m in modules)
        try:
            ok = subprocess.run([str(python), "-c", code], capture_output=True).returncode == 0
        except OSError:
            ok = False
        if ok:
            os.environ["FLOWY_VISUAL_REEXEC"] = "1"
            os.execv(str(python), [str(python), script, *argv])
    raise VisualError(f"missing {', '.join(missing)}; run: flowy-visual setup")


def load_image(path):
    from PIL import Image, ImageCms
    try:
        with Image.open(path) as opened:
            opened.load()
            icc = opened.info.get("icc_profile")
            img = opened.copy()
            mode = opened.mode
        if mode not in ("RGB", "L", "CMYK"):
            rgba = img.convert("RGBA")
            white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            img = Image.alpha_composite(white, rgba).convert("RGB")
            mode = "RGB"
        if icc:
            return ImageCms.profileToProfile(
                img, ImageCms.ImageCmsProfile(io.BytesIO(icc)), ImageCms.createProfile("sRGB"), outputMode="RGB")
        return img.convert("RGB")
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError, ImageCms.PyCMSError) as err:
        raise VisualError(f"{path}: cannot read the image ({err})")


def compare_images(reference, actual, out_dir):
    from PIL import Image, ImageChops
    ref = load_image(reference)
    act = load_image(actual)
    for path, img in ((reference, ref), (actual, act)):
        if single_colour(img.getextrema()):
            raise VisualError(f"{path}: every pixel has the same colour")
    if ref.size != act.size:
        raise VisualError(f"sizes differ: {reference} is {ref.size[0]}x{ref.size[1]}, "
                          f"{actual} is {act.size[0]}x{act.size[1]}")
    w, h = ref.size
    bands = ImageChops.difference(ref, act).split()
    mask = ImageChops.lighter(ImageChops.lighter(bands[0], bands[1]), bands[2])
    mask = mask.point(lambda v: 255 if v > TOLERANCE else 0)
    score = mask.histogram()[255] / (w * h)

    white = Image.new("RGB", (w, h), (255, 255, 255))
    diff = Image.blend(ref.convert("L").convert("RGB"), white, 0.5)
    diff.paste((255, 0, 0), mask=mask)
    side = Image.new("RGB", (2 * w + GAP, h), (255, 255, 255))
    side.paste(ref, (0, 0))
    side.paste(act, (w + GAP, 0))
    out = Path(out_dir)
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as err:
        raise VisualError(f"{out}: {err}")
    for name, img in (("diff.png", diff), ("side-by-side.png", side)):
        try:
            img.save(out / name)
        except OSError as err:
            raise VisualError(f"{out / name}: {err}")
    return score


def setup():
    venv = venv_dir()
    cmds = [
        [sys.executable, "-m", "venv", str(venv)],
        [str(venv / "bin" / "pip"), "install", "-q", "--disable-pip-version-check", "pillow", "playwright"],
        [str(venv / "bin" / "python"), "-m", "playwright", "install", "chromium"],
    ]
    for cmd in cmds:
        try:
            subprocess.run(cmd, check=True)
        except (OSError, subprocess.CalledProcessError) as err:
            raise VisualError(f"setup failed: {' '.join(cmd)} ({err})")
    print(f"visual venv ready: {venv}")
    return 0


def main(argv, script=__file__):
    args = parse_args(argv)
    try:
        if args.cmd == "setup":
            return setup()
        ensure_modules(("PIL",), argv, script)
        score = compare_images(args.reference, args.actual, args.out)
    except VisualError as err:
        print(f"flowy-visual: {err}", file=sys.stderr)
        return 2
    print(score_line(screen_name(args.reference, args.name), score))
    return verdict(score, args.max)
