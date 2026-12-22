from __future__ import annotations

import colorsys
import re
from dataclasses import dataclass


class ColorError(ValueError):
    pass


@dataclass(frozen=True)
class Color:
    r: int
    g: int
    b: int
    a: float = 1.0

    def __post_init__(self) -> None:
        if not all(isinstance(v, int) and 0 <= v <= 255 for v in (self.r, self.g, self.b)):
            raise ColorError(f"red, green and blue must be whole numbers from 0 to 255, got {(self.r, self.g, self.b)}")
        if not 0.0 <= self.a <= 1.0:
            raise ColorError(f"alpha must be between 0 and 1, got {self.a}")

    @property
    def rgb(self) -> tuple[int, int, int]:
        return (self.r, self.g, self.b)

    @property
    def hex(self) -> str:
        return f"#{self.r:02x}{self.g:02x}{self.b:02x}"

    @property
    def opaque(self) -> bool:
        return self.a >= 1.0

    def qss(self) -> str:
        if self.opaque:
            return self.hex
        return f"rgba({self.r}, {self.g}, {self.b}, {round(self.a * 255)})"

    def with_alpha(self, alpha: float) -> "Color":
        return Color(self.r, self.g, self.b, min(1.0, max(0.0, alpha)))

    def solid(self) -> "Color":
        return Color(self.r, self.g, self.b, 1.0)

    def over(self, background: "Color") -> "Color":
        if not background.opaque:
            raise ColorError("the background must be a solid colour")
        if self.opaque:
            return self
        a = self.a
        return Color(*(round(f * a + b * (1 - a)) for f, b in zip(self.rgb, background.rgb)))

    def mix(self, other: "Color", amount: float) -> "Color":
        t = min(1.0, max(0.0, amount))
        alpha = min(1.0, max(0.0, self.a * (1 - t) + other.a * t))
        return Color(*(round(a * (1 - t) + b * t) for a, b in zip(self.rgb, other.rgb)), alpha)

    @property
    def lightness(self) -> float:
        return colorsys.rgb_to_hls(self.r / 255, self.g / 255, self.b / 255)[1]

    def with_lightness(self, lightness: float) -> "Color":
        h, _l, s = colorsys.rgb_to_hls(self.r / 255, self.g / 255, self.b / 255)
        r, g, b = colorsys.hls_to_rgb(h, min(1.0, max(0.0, lightness)), s)
        return Color(round(r * 255), round(g * 255), round(b * 255), self.a)

    @property
    def luminance(self) -> float:
        def lin(c: int) -> float:
            v = c / 255
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

        return 0.2126 * lin(self.r) + 0.7152 * lin(self.g) + 0.0722 * lin(self.b)


WHITE = Color(255, 255, 255)
BLACK = Color(0, 0, 0)

_HEX = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_BARE_HEX = re.compile(r"^[0-9a-fA-F]{6}$")
_FUNC = re.compile(r"^rgba?\(([^)]*)\)$", re.IGNORECASE)


def parse(text: "str | Color") -> Color:
    if isinstance(text, Color):
        return text
    s = str(text).strip()
    if _BARE_HEX.match(s):
        s = "#" + s
    m = _HEX.match(s)
    if m:
        h = m.group(1)
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
        return Color(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)
    m = _FUNC.match(s)
    if m:
        parts = [p.strip() for p in m.group(1).split(",")]
        if len(parts) in (3, 4):
            try:
                r, g, b = (int(float(p)) for p in parts[:3])
                a = 1.0
                if len(parts) == 4:
                    a = float(parts[3][:-1]) / 100 if parts[3].endswith("%") else float(parts[3])
                return Color(r, g, b, a)
            except ValueError:
                pass
    raise ColorError(f"not a colour: {text!r} (use something like #34d9c8)")


def contrast(foreground: Color, background: Color) -> float:
    fg = foreground.over(background)
    hi, lo = sorted((fg.luminance, background.luminance), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def ensure_contrast(color: Color, against: Color, minimum: float = 4.5, *, step: float = 0.01) -> Color:
    color = color.over(against).solid()
    if contrast(color, against) >= minimum:
        return color
    darker = against.luminance > 0.179
    light = color.lightness
    while True:
        light = light - step if darker else light + step
        if light <= 0.0 or light >= 1.0:
            return BLACK if darker else WHITE
        candidate = color.with_lightness(light)
        if contrast(candidate, against) >= minimum:
            return candidate


def readable_on(background: Color, *candidates: Color) -> Color:
    best, best_ratio = candidates[0], -1.0
    for c in candidates:
        ratio = contrast(c, background)
        if ratio > best_ratio + 1e-9:
            best, best_ratio = c, ratio
    return best
