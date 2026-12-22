from __future__ import annotations

import colorsys
import json
import logging
import os
import threading
from pathlib import Path

from PIL import Image, ImageOps

log = logging.getLogger(__name__)

SAMPLE = 96
PALETTE_COLORS = 16
MIN_SATURATION = 0.22
LIGHTNESS_RANGE = (0.12, 0.92)
MIN_SHARE = 0.03
MIN_HUE_GAP = 0.06
CACHE_ENTRIES = 300


def _hls(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    return colorsys.rgb_to_hls(*(c / 255 for c in rgb))


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % rgb


def _from_hls(h: float, l: float, s: float) -> tuple[int, int, int]:
    return tuple(round(c * 255) for c in colorsys.hls_to_rgb(h, l, s))


def _open(source) -> Image.Image:
    if isinstance(source, Image.Image):
        img = source
    else:
        with Image.open(source) as src:
            img = ImageOps.exif_transpose(src)
            img.load()
    img = img.convert("RGB")
    img.thumbnail((SAMPLE, SAMPLE), Image.Resampling.BILINEAR)
    return img


def dominant_colors(source, count: int = 4) -> list[str]:
    img = _open(source)
    quant = img.quantize(colors=PALETTE_COLORS, method=Image.Quantize.MEDIANCUT)
    palette = quant.getpalette() or []
    total = img.width * img.height
    found: list[tuple[float, tuple[int, int, int]]] = []
    for n, index in sorted(quant.getcolors() or [], reverse=True):
        rgb = tuple(palette[index * 3:index * 3 + 3])
        if len(rgb) != 3:
            continue
        h, l, s = _hls(rgb)
        if s < MIN_SATURATION or not LIGHTNESS_RANGE[0] <= l <= LIGHTNESS_RANGE[1] or n / total < MIN_SHARE:
            continue
        found.append((n / total * (0.5 + s), rgb))
    found.sort(key=lambda item: item[0], reverse=True)
    chosen: list[tuple[int, int, int]] = []
    for _score, rgb in found:
        h, l, _s = _hls(rgb)
        clash = False
        for other in chosen:
            oh, ol, _os = _hls(other)
            gap = min(abs(h - oh), 1 - abs(h - oh))
            if gap < MIN_HUE_GAP and abs(l - ol) < 0.25:
                clash = True
                break
        if not clash:
            chosen.append(rgb)
        if len(chosen) == count:
            break
    return [_hex(rgb) for rgb in chosen]


def accent_candidates(source, count: int = 4) -> list[str]:
    out: list[str] = []
    for hexcolor in dominant_colors(source, count):
        h, l, s = _hls(tuple(int(hexcolor[i:i + 2], 16) for i in (1, 3, 5)))
        fixed = _hex(_from_hls(h, min(0.68, max(0.42, l)), max(0.55, s)))
        if fixed not in out:
            out.append(fixed)
    return out


class PaletteCache:

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._data: dict[str, list[str]] | None = None
        self._lock = threading.RLock()

    def _load(self) -> dict[str, list[str]]:
        if self._data is None:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                self._data = {k: [c for c in v if isinstance(c, str)] for k, v in raw.items() if isinstance(v, list)}
            except (OSError, ValueError, AttributeError):
                self._data = {}
        return self._data

    def get(self, key: str) -> list[str] | None:
        with self._lock:
            return self._load().get(key)

    def put(self, key: str, colors: list[str]) -> None:
        with self._lock:
            data = self._load()
            data.pop(key, None)
            data[key] = list(colors)
            while len(data) > CACHE_ENTRIES:
                data.pop(next(iter(data)))
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(data), encoding="utf-8")
                os.replace(tmp, self.path)
            except OSError as exc:
                log.warning("could not save the colour cache: %s", exc)

    def accents_for(self, source, key: str | None = None, count: int = 4) -> list[str]:
        key = key or file_key(source)
        hit = self.get(key)
        if hit is not None:
            return hit[:count]
        try:
            colors = accent_candidates(source, count)
        except (OSError, ValueError) as exc:
            log.warning("colours of %s not read: %s", source, exc)
            return []
        self.put(key, colors)
        return colors


def file_key(path) -> str:
    try:
        st = os.stat(path)
        return f"file:{os.path.abspath(path)}:{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return f"file:{os.path.abspath(str(path))}:missing"
