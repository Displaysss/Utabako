from __future__ import annotations

import hashlib
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

from app.gui.theme.color import parse

log = logging.getLogger(__name__)

RENDER_VERSION = 1
GRID = 160
MAX_SIDE = 1600
KEEP_FILES = 12

BLUR_RANGE = (0, 40)
DIM_RANGE = (0.0, 0.8)

_GLOWS = (
    (0.12, 0.18, 520, 420, (52, 217, 200), 0.38, 0.45),
    (0.88, 0.22, 560, 460, (255, 120, 170), 0.30, 0.40),
    (0.55, 1.00, 640, 520, (120, 110, 255), 0.30, 0.35),
)
_LIGHT_COLORS = {1: (255, 150, 190), 2: (150, 170, 255)}
_ARTBOARD = (1200, 760)
_WINDOW = {"dark": "#0a0f1e", "light": "#e9f2f6"}


@dataclass(frozen=True)
class BackgroundSpec:
    mode: str = "dark"
    image: str = ""
    blur: int = 18
    dim: float = 0.25
    glows: tuple[str, ...] = ()

    def normalized(self) -> "BackgroundSpec":
        return BackgroundSpec(self.mode if self.mode in _WINDOW else "dark", (self.image or "").strip(),
                              int(min(BLUR_RANGE[1], max(BLUR_RANGE[0], round(self.blur)))),
                              round(min(DIM_RANGE[1], max(DIM_RANGE[0], float(self.dim))), 3), _clean_glows(self.glows))


def _clean_glows(glows) -> tuple[str, ...]:
    try:
        out = tuple(parse(g).solid().hex for g in (glows or ()))
    except Exception:
        return ()
    return out if len(out) == len(_GLOWS) else ()


def bucket(width: int, height: int) -> tuple[int, int]:
    w = max(GRID, -(-int(width) // GRID) * GRID)
    h = max(GRID, -(-int(height) // GRID) * GRID)
    longest = max(w, h)
    if longest > MAX_SIDE:
        scale = MAX_SIDE / longest
        w, h = max(GRID // 2, round(w * scale)), max(GRID // 2, round(h * scale))
    return w, h


def render_gradient(mode: str, size: tuple[int, int], glows: tuple[str, ...] = ()) -> Image.Image:
    mode = mode if mode in _WINDOW else "dark"
    glows = _clean_glows(glows)
    w, h = size
    img = Image.new("RGB", size, parse(_WINDOW[mode]).rgb)
    scale = ((w / _ARTBOARD[0]) + (h / _ARTBOARD[1])) / 2
    base = Image.radial_gradient("L").point(lambda v: min(255, round(v * 255 / 180)))
    falloff = ImageOps.invert(base)
    for index, (fx, fy, rx, ry, color, a_dark, a_light) in enumerate(_GLOWS):
        if glows:
            color = parse(glows[index]).rgb
        elif mode == "light" and index in _LIGHT_COLORS:
            color = _LIGHT_COLORS[index]
        alpha = a_dark if mode == "dark" else a_light
        gw, gh = max(2, round(2 * rx * 0.7 * scale)), max(2, round(2 * ry * 0.7 * scale))
        mask = falloff.resize((gw, gh), Image.Resampling.BICUBIC).point(lambda v, a=alpha: round(v * a))
        glow = Image.new("RGB", (gw, gh), color)
        img.paste(glow, (round(fx * w - gw / 2), round(fy * h - gh / 2)), mask)
    return img


def render_image(path: str | Path, mode: str, size: tuple[int, int], blur: int, dim: float) -> Image.Image:
    spec = BackgroundSpec(mode, str(path), blur, dim).normalized()
    with Image.open(path) as src:
        src = ImageOps.exif_transpose(src).convert("RGB")
        img = ImageOps.fit(src, size, Image.Resampling.LANCZOS)
    if spec.blur:
        img = img.filter(ImageFilter.GaussianBlur(spec.blur * size[0] / 1200))
    if spec.dim:
        img = Image.blend(img, Image.new("RGB", size, parse(_WINDOW[spec.mode]).rgb), spec.dim)
    return img


def check_picture(path: str | Path) -> str | None:
    try:
        with Image.open(path) as img:
            width, height = img.size
    except FileNotFoundError:
        return "That file does not exist."
    except Exception as exc:
        return f"That file cannot be used as a picture ({type(exc).__name__})."
    if width < 2 or height < 2:
        return "That picture is too small to use."
    return None


def cache_key(spec: BackgroundSpec, size: tuple[int, int]) -> str:
    spec = spec.normalized()
    parts = [str(RENDER_VERSION), spec.mode, f"{size[0]}x{size[1]}"]
    if not spec.image and spec.glows:
        parts.append("glows=" + ",".join(spec.glows))
    if spec.image:
        try:
            st = os.stat(spec.image)
            parts += [os.path.abspath(spec.image), str(st.st_mtime_ns), str(st.st_size), str(spec.blur), str(spec.dim)]
        except OSError:
            parts += [os.path.abspath(spec.image), "missing"]
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:20]


class BackgroundCache:

    def __init__(self, folder: Path | str) -> None:
        self.folder = Path(folder)

    def path_for(self, spec: BackgroundSpec, size: tuple[int, int]) -> Path:
        return self.folder / f"bg-{cache_key(spec, size)}.jpg"

    def ensure(self, spec: BackgroundSpec, window_size: tuple[int, int]) -> Path | None:
        spec = spec.normalized()
        size = bucket(*window_size)
        path = self.path_for(spec, size)
        if path.exists():
            try:
                os.utime(path)
            except OSError:
                pass
            return path
        try:
            img = (render_image(spec.image, spec.mode, size, spec.blur, spec.dim) if spec.image
                   else render_gradient(spec.mode, size, spec.glows))
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            img.save(tmp, format="JPEG", quality=92)
            os.replace(tmp, path)
        except Exception as exc:
            log.warning("background not made (%s): %s", spec.image or "gradient", exc)
            return None
        self.clean()
        return path

    def clean(self, keep: int = KEEP_FILES) -> int:
        try:
            files = sorted(self.folder.glob("bg-*.jpg"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            return 0
        gone = 0
        for p in files[keep:]:
            try:
                p.unlink()
                gone += 1
            except OSError:
                pass
        return gone
