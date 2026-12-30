"""flowy-visual: compare two screens as PNGs; set up the venv with Pillow and Playwright.

Pillow is imported inside functions only, so this module loads without it.
"""
import argparse
import importlib.util
import io
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import sys
from pathlib import Path

from flowy_launch import script_argv

TOLERANCE = 16
TILE = 32
SHIFT = 4
TILE_THRESHOLD = 8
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


DEADLINE_S = 25
_META_CHARSET = re.compile(rb"<meta\s[^>]*charset\s*=", re.IGNORECASE)
_COMMENT = re.compile(rb"<!--.*?(?:-->|\Z)", re.DOTALL)
_BOMS = (b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")


def parse_size(text):
    match = re.fullmatch(r"([1-9]\d*)x([1-9]\d*)", text)
    if not match:
        raise argparse.ArgumentTypeError(f"not WxH with positive integers: {text}")
    return int(match.group(1)), int(match.group(2))


def parse_scale(text):
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        raise argparse.ArgumentTypeError(f"not a positive integer: {text}")
    return value


def declares_charset(head, content_type=""):
    if "charset=" in content_type.lower():
        return True
    if head.startswith(_BOMS):
        return True
    return bool(_META_CHARSET.search(_COMMENT.sub(b"", head[:1024])))


def _warn_charset(source):
    print(f"flowy-visual: warning: {source}: no charset declared", file=sys.stderr)


def _prepare_out(out):
    path = Path(out)
    try:
        path.unlink(missing_ok=True)
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as err:
        raise VisualError(f"{out}: {err}")
    return path


def capture_html(path, out, *, select, size, scale=2, before=None):
    if os.path.isfile(path) and _same_file(path, out):
        raise VisualError(f"{out} is the input {path}; choose another --out")
    _prepare_out(out)
    if not os.path.isfile(path):
        raise VisualError(f"{path}: no such file")
    try:
        with open(path, "rb") as fh:
            head = fh.read(1024)
        url = Path(path).resolve().as_uri()
    except OSError as err:
        raise VisualError(f"{path}: {err}")
    if not declares_charset(head):
        _warn_charset(path)
    _capture(url, path, out, select, size, scale, before, warn=False)


def capture_url(url, out, *, select, size, scale=2, before=None):
    _prepare_out(out)
    _capture(url, url, out, select, size, scale, before, warn=True)


def _first_line(err):
    lines = str(err).strip().splitlines()
    return lines[0] if lines else err.__class__.__name__


def _capture(url, source, out, select, size, scale, before, warn):
    import time
    from playwright.sync_api import sync_playwright, Error
    start = time.monotonic()

    def wait_ms(cap_s):
        return max(1, int(min(cap_s, DEADLINE_S - (time.monotonic() - start)) * 1000))

    def run_js(body, cap_s, timeout_msg):
        """Run async JS in the page; the deadline is kept here, not by the page's timers."""
        page.evaluate(
            "() => { window.__flowy = {s: 'pending'}; Promise.resolve().then(async () => {\n" + body + "\n})"
            ".then(() => { window.__flowy = {s: 'ok'}; }, "
            "e => { window.__flowy = {s: 'err', m: String((e && e.message) || e)}; }); }")
        limit = time.monotonic() + wait_ms(cap_s) / 1000
        while True:
            state = page.evaluate("() => window.__flowy")
            if not state or state.get("s") == "ok":
                return
            if state.get("s") == "err":
                raise VisualError(state.get("m") or "error")
            if time.monotonic() >= limit:
                raise VisualError(timeout_msg)
            page.wait_for_timeout(50)

    def fonts():
        try:
            run_js("await document.fonts.ready;", DEADLINE_S, "fonts not ready")
        except VisualError as err:
            raise VisualError(f"{source}: {err}")

    out_path = Path(out)
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(timeout=wait_ms(20))
        except Error as err:
            raise VisualError(f"cannot start the browser: {_first_line(err)}; run: flowy-visual setup")
        try:
            page = browser.new_page(viewport={"width": size[0], "height": size[1]},
                                    device_scale_factor=scale, reduced_motion="reduce")
            response = page.goto(url, wait_until="load", timeout=wait_ms(20))
            if warn and response is not None:
                try:
                    head = response.body()[:1024]
                except Error:
                    head = b""
                if not declares_charset(head, response.headers.get("content-type", "")):
                    _warn_charset(source)
            fonts()
            if before:
                try:
                    run_js(before, 5, "--before timed out")
                except VisualError as err:
                    msg = str(err)
                    raise VisualError(msg if msg.startswith("--before") else f"--before: {msg}")
                except Error as err:
                    raise VisualError(f"--before: {_first_line(err)}")
                fonts()
            element = page.locator(select).first
            try:
                element.wait_for(state="visible", timeout=wait_ms(5))
            except Error as err:
                if "Timeout" in str(err):
                    raise VisualError(f"{source}: selector '{select}' matches nothing visible")
                raise
            data = element.screenshot(type="png", animations="disabled", caret="hide", scale="device",
                                      timeout=wait_ms(10))
        except Error as err:
            raise VisualError(f"{source}: {_first_line(err)}")
        finally:
            try:
                browser.close()
            except Error:
                pass
    _publish(data, out_path, out, source)


def _publish(data, out_path, out, source):
    """Validate this capture's own bytes in a private file, then move it to `out` atomically."""
    import tempfile
    try:
        fd, tmp = tempfile.mkstemp(dir=out_path.parent, prefix=".flowy-visual-", suffix=".png")
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    except OSError as err:
        raise VisualError(f"{out}: {err}")
    try:
        try:
            img = load_image(tmp)
        except VisualError:
            raise VisualError(f"{out}: cannot read the captured image")
        solid = single_colour(img.getextrema())
        try:
            os.replace(tmp, out_path)
        except OSError as err:
            raise VisualError(f"{out}: {err}")
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    if solid:
        raise VisualError(f"{out}: every pixel has the same colour (captured from {source})")


def parse_args(argv):
    parser = _Parser(prog="flowy-visual")
    sub = parser.add_subparsers(dest="cmd", required=True)
    cmp_ = sub.add_parser("compare", help="compare two PNGs of the same size")
    cmp_.add_argument("reference")
    cmp_.add_argument("actual")
    cmp_.add_argument("--out", required=True, help="folder for side-by-side.png and diff.png")
    cmp_.add_argument("--name", help="screen name (default: the reference file name)")
    cmp_.add_argument("--metric", choices=("tiles", "pixels"), default="tiles",
                      help="tiles: share of content tiles of 32 px that differ, after a shift of up to 4 px; "
                           "pixels: share of pixels that differ by more than 16 of 255")
    cmp_.add_argument("--max", type=_max_score, default=None, help="highest passing score")
    for name, what in (("capture-html", "file"), ("capture-url", "url")):
        cap = sub.add_parser(name, help=f"capture one element of a page ({what})")
        cap.add_argument(what)
        cap.add_argument("--select", required=True, help="CSS selector of the element")
        cap.add_argument("--size", required=True, type=parse_size, help="viewport WxH")
        cap.add_argument("--scale", type=parse_scale, default=2, help="device scale factor")
        cap.add_argument("--before", help="JavaScript to run before the capture")
        cap.add_argument("--out", required=True, help="PNG to write")
    run = sub.add_parser("run", help="capture and compare the configured screens")
    run.add_argument("screen", help="a screen name or all")
    run.add_argument("--out", help="output folder; one subfolder per screen")
    run.add_argument("--json", action="store_true", help="print JSON")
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


def tile_spans(length):
    spans = [(start, min(start + TILE, length)) for start in range(0, length, TILE)]
    if len(spans) > 1 and spans[-1][1] - spans[-1][0] < 2 * SHIFT:
        last = spans.pop()
        spans[-1] = (spans[-1][0], last[1])
    return spans


def _has(module):
    return importlib.util.find_spec(module) is not None


def _probe(module):
    """Import statement that fails when the module or a component flowy-visual needs is unusable."""
    if module == "PIL":
        return "from PIL import features; assert features.check('littlecms2'), 'Pillow without LittleCMS'"
    return f"import {module}"


def _usable(module):
    if not _has(module):
        return False
    if module == "PIL":
        try:
            from PIL import features
            return bool(features.check("littlecms2"))
        except ImportError:
            return False
    return True


def ensure_modules(modules, argv, script):
    missing = [m for m in modules if not _usable(m)]
    if not missing:
        return
    python = venv_dir() / "bin" / "python"
    if (os.environ.get("FLOWY_VISUAL_REEXEC") != "1" and sys.executable != str(python) and python.is_file()):
        code = "; ".join(_probe(m) for m in modules)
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
            transparent = "transparency" in opened.info
        if mode == "I" or mode.startswith("I;16"):
            img = img.point(lambda v: v * (1 / 256)).convert("L")
            mode = "L"
            transparent = False
        if transparent or mode not in ("RGB", "L", "CMYK"):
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


def _same_file(a, b):
    if os.path.realpath(a) == os.path.realpath(b):
        return True
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _channel_max(a, b):
    from PIL import ImageChops
    bands = ImageChops.difference(a, b).split()
    return ImageChops.lighter(ImageChops.lighter(bands[0], bands[1]), bands[2])


def _tile_score(ref, act):
    """Share of content tiles that differ, and the boxes of the differing tiles."""
    from PIL import ImageStat
    w, h = ref.size
    base = _channel_max(ref, act)
    open_tiles, content, flat_differing = [], 0, []
    for y0, y1 in tile_spans(h):
        for x0, x1 in tile_spans(w):
            box = (x0, y0, x1, y1)
            if single_colour(ref.crop(box).getextrema()) and single_colour(act.crop(box).getextrema()):
                if base.crop(box).getextrema()[1] <= TILE_THRESHOLD:
                    continue
                content += 1
                flat_differing.append(box)
                continue
            content += 1
            open_tiles.append(box)
    offsets = sorted(((dx, dy) for dx in range(-SHIFT, SHIFT + 1) for dy in range(-SHIFT, SHIFT + 1)),
                     key=lambda o: (abs(o[0]) + abs(o[1]), o))
    for dx, dy in offsets:
        if not open_tiles:
            break
        if (dx, dy) == (0, 0):
            diff = base
        else:
            shifted = ref.copy()
            shifted.paste(act, (-dx, -dy))
            diff = _channel_max(ref, shifted)
        ox0, ox1 = max(0, -dx), min(w, w - dx)
        oy0, oy1 = max(0, -dy), min(h, h - dy)
        still = []
        for box in open_tiles:
            x0, y0 = max(box[0], ox0), max(box[1], oy0)
            x1, y1 = min(box[2], ox1), min(box[3], oy1)
            if x1 <= x0 or y1 <= y0:
                still.append(box)
                continue
            total = ImageStat.Stat(diff.crop(box)).sum[0]
            if total / ((x1 - x0) * (y1 - y0)) > TILE_THRESHOLD:
                still.append(box)
        open_tiles = still
    boxes = flat_differing + open_tiles
    return (len(boxes) / content if content else 0.0), boxes


def compare_images(reference, actual, out_dir, metric="tiles"):
    from PIL import Image
    ref = load_image(reference)
    act = load_image(actual)
    for path, img in ((reference, ref), (actual, act)):
        if single_colour(img.getextrema()):
            sizes = ""
            if ref.size != act.size:
                sizes = (f" (sizes differ: {reference} is {ref.size[0]}x{ref.size[1]}, "
                         f"{actual} is {act.size[0]}x{act.size[1]})")
            raise VisualError(f"{path}: every pixel has the same colour{sizes}")
    if ref.size != act.size:
        raise VisualError(f"sizes differ: {reference} is {ref.size[0]}x{ref.size[1]}, "
                          f"{actual} is {act.size[0]}x{act.size[1]}")
    w, h = ref.size
    white = Image.new("RGB", (w, h), (255, 255, 255))
    diff = Image.blend(ref.convert("L").convert("RGB"), white, 0.5)
    if metric == "pixels":
        mask = _channel_max(ref, act).point(lambda v: 255 if v > TOLERANCE else 0)
        score = mask.histogram()[255] / (w * h)
        diff.paste((255, 0, 0), mask=mask)
    else:
        score, boxes = _tile_score(ref, act)
        from PIL import ImageDraw
        draw = ImageDraw.Draw(diff)
        for x0, y0, x1, y1 in boxes:
            draw.rectangle([x0, y0, x1 - 1, y1 - 1], outline=(255, 0, 0), width=2)
    side = Image.new("RGB", (2 * w + GAP, h), (255, 255, 255))
    side.paste(ref, (0, 0))
    side.paste(act, (w + GAP, 0))
    out = Path(out_dir)
    for target in (out / "diff.png", out / "side-by-side.png"):
        for source in (reference, actual):
            if _same_file(target, source):
                raise VisualError(f"{target} would overwrite the input {source}; choose another --out")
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


def _size_of(section, name):
    screen = section["screens"][name]
    text = screen.get("size") or section.get("size")
    return parse_size(text) if text else None


def screen_sources(section, name, root):
    root = Path(root)
    screen = section["screens"][name]
    top = section.get("reference") or {}
    ref = screen.get("reference")
    if ref is None:
        reference = ("png", root / top["pngs"] / f"{name}.png")
    elif "png" in ref:
        reference = ("png", root / ref["png"])
    else:
        reference = ("html", root / top["html"], ref["select"], ref.get("before"))
    app = screen["app"]
    if isinstance(app, str):
        app_src = ("command", app)
    elif "url" in app:
        app_src = ("url", app["url"], app["select"], app.get("before"))
    else:
        app_src = ("html", root / app["html"], app["select"], app.get("before"))
    return {"reference": reference, "app": app_src, "size": _size_of(section, name)}


def needs_browser(sources):
    return sources["reference"][0] == "html" or sources["app"][0] in ("url", "html")


def select_screens(section, arg):
    import flowy_design
    names = flowy_design.screen_names(section)
    if arg == "all":
        return names
    if arg in names:
        return [arg]
    raise VisualError(f"unknown screen '{arg}'; screens: {', '.join(names)}")


def run_screens(names, section, one):
    import flowy_design
    entries, code = [], 0
    for name in names:
        limit = flowy_design.max_score(section, name)
        entry = {"name": name, "score": None, "max_score": limit, "side_by_side": None, "diff": None}
        try:
            entry["score"], entry["side_by_side"], entry["diff"] = one(name)
        except VisualError as err:
            entry["error"] = str(err)
            code = 2
        else:
            if code == 0 and verdict(entry["score"], limit):
                code = 1
        entries.append(entry)
    return entries, code


def _workspace_dir(script):
    try:
        proc = subprocess.run([*script_argv(Path(script).resolve().parent / "flowy"), "ws", "dir"],
                              capture_output=True, text=True)
    except OSError as err:
        raise VisualError(f"cannot find the workspace: {err}")
    if proc.returncode != 0:
        raise VisualError((proc.stderr or "").strip() or "cannot find the workspace")
    return proc.stdout.strip()


def _repo_root():
    try:
        proc = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    except OSError:
        return Path.cwd()
    return Path(proc.stdout.strip()) if proc.returncode == 0 and proc.stdout.strip() else Path.cwd()


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        proc.kill()


def _capture_app(src, actual, size, root):
    kind = src[0]
    if kind == "command":
        cmd = src[1].replace("{out}", shlex.quote(str(actual)))
        try:
            proc = subprocess.Popen(cmd, shell=True, cwd=root, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE, start_new_session=True)
        except OSError as err:
            raise VisualError(f"capture command failed: {err}")
        try:
            _, err_bytes = proc.communicate(timeout=300)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            try:
                proc.communicate(timeout=10)
            except (subprocess.TimeoutExpired, OSError):
                pass
            raise VisualError("capture command timed out after 300 s")
        except OSError as err:
            _kill_group(proc)
            raise VisualError(f"capture command failed: {err}")
        if proc.returncode != 0:
            lines = (err_bytes or b"").decode("utf-8", errors="replace").strip().splitlines()
            raise VisualError(f"capture command exited {proc.returncode}: {lines[-1] if lines else ''}".rstrip(": "))
        if not actual.is_file():
            raise VisualError(f"capture command wrote no {actual}")
        return
    fn = capture_url if kind == "url" else capture_html
    fn(src[1], actual, select=src[2], size=size, scale=2, before=src[3])


def _input_paths(section, root):
    paths = []
    for n in section["screens"]:
        src = screen_sources(section, n, root)
        for part in (src["reference"], src["app"]):
            if part[0] in ("png", "html"):
                paths.append(part[1])
    return paths


def _run_one(section, name, root, out_arg):
    src = screen_sources(section, name, root)
    if out_arg:
        out = Path(out_arg).resolve() / name
    else:
        out = (Path(root) / (section.get("out") or "target/visual/{screen}").replace("{screen}", name)).resolve()
    names = ("reference.png", "actual.png", "diff.png", "side-by-side.png")
    for target in names:
        for source in _input_paths(section, root):
            if _same_file(out / target, source):
                raise VisualError(f"{out / target} would overwrite the input {source}; choose another --out")
    tmp = None
    try:
        out.mkdir(parents=True, exist_ok=True)
        for old in names:
            (out / old).unlink(missing_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix=".run-", dir=out))
        ref_src = src["reference"]
        shown = {}
        if ref_src[0] == "png":
            if not ref_src[1].is_file():
                raise VisualError(f"{ref_src[1]}: no such file")
            shutil.copyfile(ref_src[1], tmp / "reference.png")
            shown[str(tmp / "reference.png")] = str(ref_src[1])
        else:
            capture_html(ref_src[1], tmp / "reference.png", select=ref_src[2], size=src["size"],
                         scale=2, before=ref_src[3])
            shown[str(tmp / "reference.png")] = str(out / "reference.png")
        shown[str(tmp / "actual.png")] = str(out / "actual.png")
        shown[str(tmp)] = str(out)
        _capture_app(src["app"], tmp / "actual.png", src["size"], root)
        try:
            score = compare_images(tmp / "reference.png", tmp / "actual.png", tmp)
        except VisualError as err:
            msg = str(err)
            for key in sorted(shown, key=len, reverse=True):
                msg = msg.replace(key, shown[key])
            raise VisualError(msg)
        for fname in names:
            os.replace(tmp / fname, out / fname)
    except OSError as err:
        raise VisualError(str(err))
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)
    return score, str(out / "side-by-side.png"), str(out / "diff.png")


def run_command(args, argv, script):
    import flowy_design
    ws = _workspace_dir(script)
    try:
        section = flowy_design.load(ws)
    except flowy_design.flowy_links.YamlLoadError as err:
        raise VisualError(str(err))
    if section is None:
        raise VisualError(f"no design section in {ws}/flowy.yaml")
    found = flowy_design.problems(section)
    if found:
        for msg in found:
            print(f"flowy-visual: {msg}", file=sys.stderr)
        return 2
    root = _repo_root()
    names = select_screens(section, args.screen)
    modules = ("PIL",)
    if any(needs_browser(screen_sources(section, n, root)) for n in names):
        modules = ("PIL", "playwright")
    ensure_modules(modules, argv, script)
    entries, code = run_screens(names, section, lambda n: _run_one(section, n, root, args.out))
    for entry in entries:
        if "error" in entry:
            print(f"flowy-visual: {entry['name']}: {entry['error']}", file=sys.stderr)
    if args.json:
        print(json.dumps({"screens": entries, "exit": code}))
        return code
    for entry in entries:
        if "error" not in entry:
            print(score_line(entry["name"], entry["score"]))
    return code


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
        if args.cmd in ("capture-html", "capture-url"):
            ensure_modules(("PIL", "playwright"), argv, script)
            fn, src = (capture_html, args.file) if args.cmd == "capture-html" else (capture_url, args.url)
            fn(src, args.out, select=args.select, size=args.size, scale=args.scale, before=args.before)
            return 0
        if args.cmd == "run":
            return run_command(args, argv, script)
        ensure_modules(("PIL",), argv, script)
        score = compare_images(args.reference, args.actual, args.out, args.metric)
    except VisualError as err:
        print(f"flowy-visual: {err}", file=sys.stderr)
        return 2
    print(score_line(screen_name(args.reference, args.name), score))
    return verdict(score, args.max)
