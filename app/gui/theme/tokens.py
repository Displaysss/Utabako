from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Iterable

from app.gui.theme.color import BLACK, WHITE, Color, ColorError, contrast, ensure_contrast, parse, readable_on

log = logging.getLogger(__name__)

MODES = ("dark", "light")
DENSITIES = ("comfortable", "compact")

DEFAULT_ACCENT = "#34d9c8"
ACCENTS: dict[str, str] = {
    "Teal": "#34d9c8", "Sakura": "#ff78aa", "Violet": "#8a7bff", "Amber": "#ffb454", "Lime": "#9be15d", "Sky": "#5bb8ff",
}

FONT_BODY: tuple[str, ...] = ("Inter", "Segoe UI Variable Text", "Segoe UI", "Helvetica Neue", "Noto Sans", "Arial",
                              "Yu Gothic UI", "Meiryo UI", "Noto Sans JP", "Noto Sans CJK JP")
FONT_HEADING: tuple[str, ...] = ("Space Grotesk",)

_JP_FALLBACK = ("Yu Gothic UI", "Meiryo UI", "Noto Sans JP", "Noto Sans CJK JP")
_LATIN_FALLBACK = ("Segoe UI Variable Text", "Segoe UI", "Helvetica Neue", "Noto Sans", "Arial")
FONT_CHOICES: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {
    "inter": ("Inter", FONT_BODY, FONT_HEADING),
    "space_grotesk": ("Space Grotesk", ("Space Grotesk",) + _LATIN_FALLBACK + _JP_FALLBACK, FONT_HEADING),
    "noto_sans_jp": ("Noto Sans JP", ("Noto Sans JP",) + _LATIN_FALLBACK + ("Yu Gothic UI", "Meiryo UI", "Noto Sans CJK JP"), FONT_HEADING),
    "rounded": ("Rounded", ("Nunito", "M PLUS Rounded 1c", "Varela Round", "Quicksand") + _LATIN_FALLBACK + _JP_FALLBACK,
                ("Nunito", "M PLUS Rounded 1c", "Varela Round", "Quicksand")),
}

RADIUS_RANGE = (0, 28)
OPACITY_RANGE = (0.25, 1.0)
FONT_PX_RANGE = (11, 20)

TEXT_RATIO = 4.5
UI_RATIO = 3.0

_SAFE_FAMILY = re.compile(r"^[\w][\w .\-]*$")


@dataclass(frozen=True)
class ThemeSpec:
    mode: str = "dark"
    accent: str = DEFAULT_ACCENT
    panel_opacity: float | None = None
    radius: int = 18
    density: str = "comfortable"
    font_px: int = 14
    font_body: tuple[str, ...] = FONT_BODY
    font_heading: tuple[str, ...] = FONT_HEADING

    def normalized(self) -> "ThemeSpec":
        mode = self.mode if self.mode in MODES else "dark"
        try:
            accent = parse(self.accent).solid().hex
        except ColorError:
            log.warning("accent %r is not a colour; using the default", self.accent)
            accent = DEFAULT_ACCENT
        opacity = self.panel_opacity
        if opacity is not None:
            opacity = round(min(OPACITY_RANGE[1], max(OPACITY_RANGE[0], float(opacity))), 3)
        return ThemeSpec(mode=mode, accent=accent, panel_opacity=opacity,
                         radius=int(min(RADIUS_RANGE[1], max(RADIUS_RANGE[0], round(self.radius)))),
                         density=self.density if self.density in DENSITIES else "comfortable",
                         font_px=int(min(FONT_PX_RANGE[1], max(FONT_PX_RANGE[0], round(self.font_px)))),
                         font_body=tuple(f for f in self.font_body if _SAFE_FAMILY.match(f)) or FONT_BODY,
                         font_heading=tuple(f for f in self.font_heading if _SAFE_FAMILY.match(f)))


_BASE: dict[str, dict[str, object]] = {
    "dark": dict(window="#0a0f1e", panel="#141b30", opacity=0.58, panel_border="rgba(255,255,255,.12)", line="rgba(255,255,255,.12)",
                 text="#eef2ff", muted="#a9b3cf", control="rgba(255,255,255,.08)", control_hover="rgba(255,255,255,.14)",
                 control_pressed="rgba(255,255,255,.20)", track="rgba(255,255,255,.14)", handle="rgba(255,255,255,.22)",
                 handle_hover="rgba(255,255,255,.36)", soft=0.16, selection=0.34),
    "light": dict(window="#e9f2f6", panel="#ffffff", opacity=0.60, panel_border="rgba(255,255,255,.85)", line="rgba(20,32,43,.12)",
                  text="#14202b", muted="#465766", control="rgba(20,32,43,.06)", control_hover="rgba(20,32,43,.10)",
                  control_pressed="rgba(20,32,43,.16)", track="rgba(20,32,43,.14)", handle="rgba(20,32,43,.28)",
                  handle_hover="rgba(20,32,43,.44)", soft=0.12, selection=0.26),
}

_STATE_BASE = {"danger": "#ff5d73", "success": "#3fcf8e", "warning": "#ffb454"}

_HEIGHTS = {
    "comfortable": dict(button=44, input=38, nav=44, seg=36, chip=32, preset=64),
    "compact": dict(button=34, input=30, nav=36, seg=30, chip=26, preset=50),
}


@dataclass(frozen=True)
class Theme:
    spec: ThemeSpec
    colors: dict[str, Color]
    variables: dict[str, str] = field(repr=False)
    palette: dict[str, Color] = field(repr=False)
    palette_disabled: dict[str, Color] = field(repr=False)
    families: tuple[str, ...]
    base_px: int

    @property
    def mode(self) -> str:
        return self.spec.mode


def default_opacity(mode: str) -> float:
    return float(_BASE[mode if mode in _BASE else "dark"]["opacity"])


FONT_OWN: dict[str, tuple[str, ...]] = {
    "inter": ("Inter",), "space_grotesk": ("Space Grotesk",), "noto_sans_jp": ("Noto Sans JP",),
    "rounded": ("Nunito", "M PLUS Rounded 1c", "Varela Round", "Quicksand"),
}


def font_available(name: str, installed: Iterable[str] | None) -> bool:
    if installed is None:
        return True
    return bool(pick_families(FONT_OWN.get(name, ()), installed))


def _tint(accent: Color, alpha: float, text: Color, under: Color) -> Color:
    while alpha > 0.02:
        tint = accent.with_alpha(alpha)
        if contrast(text, tint.over(under)) >= TEXT_RATIO:
            return tint
        alpha -= 0.02
    return accent.with_alpha(0.02)


def pick_families(stack: Iterable[str], installed: Iterable[str] | None) -> tuple[str, ...]:
    if installed is None:
        return ()
    by_lower = {name.lower(): name for name in installed}
    return tuple(by_lower[f.lower()] for f in stack if f.lower() in by_lower)


def build_theme(spec: ThemeSpec | None = None, *, installed_fonts: Iterable[str] | None = None) -> Theme:
    spec = (spec or ThemeSpec()).normalized()
    base = _BASE[spec.mode]
    c = lambda key: parse(base[key])

    window = c("window")
    opacity = spec.panel_opacity if spec.panel_opacity is not None else float(base["opacity"])
    panel = c("panel").with_alpha(opacity)
    panel_solid = panel.over(window)
    text, muted = c("text"), c("muted")
    control = c("control")
    control_solid = control.over(panel_solid)

    accent = ensure_contrast(parse(spec.accent), panel_solid, TEXT_RATIO)
    accent_text = readable_on(accent, WHITE, accent.with_lightness(0.07))
    shift = BLACK if accent_text == WHITE else WHITE
    accent_hover, accent_pressed = accent.mix(shift, 0.14), accent.mix(shift, 0.26)
    soft = _tint(accent, float(base["soft"]), text, panel_solid)
    selection = _tint(accent, float(base["selection"]), text, control_solid)
    states = {name: ensure_contrast(parse(hexcolor), panel_solid, TEXT_RATIO) for name, hexcolor in _STATE_BASE.items()}

    glass = c("panel").with_alpha(min(0.92, opacity + 0.12))
    colors: dict[str, Color] = {
        "glass": glass,
        "window": window, "panel": panel, "panel_solid": panel_solid, "panel_border": c("panel_border"), "line": c("line"),
        "text": text, "muted": muted, "disabled": muted.with_alpha(0.55),
        "control": control, "control_solid": control_solid, "control_hover": c("control_hover"), "control_pressed": c("control_pressed"),
        "track": c("track"), "handle": c("handle"), "handle_hover": c("handle_hover"),
        "accent": accent, "accent_hover": accent_hover, "accent_pressed": accent_pressed, "accent_text": accent_text,
        "accent_soft": soft, "selection": selection, "popup": panel_solid, **states,
    }

    heights = _HEIGHTS[spec.density]
    px = spec.font_px
    r = spec.radius
    heading = pick_families(spec.font_heading, installed_fonts)
    metrics = {
        "radius_panel": r,
        "radius_control": min(round(r * 2 / 3), min(heights["input"], heights["seg"]) // 2 - 1),
        "radius_small": min(round(r / 2), min(heights["input"], heights["seg"]) // 2 - 1),
        "h_button": heights["button"] - 2, "h_input": heights["input"] - 2, "h_nav": heights["nav"] - 2, "h_seg": heights["seg"] - 2,
        "h_chip": heights["chip"] - 2, "h_preset": heights["preset"] - 2, "radius_chip": round(heights["chip"] // 2 * min(1.0, r / 18)),
        "font_px": px, "font_px_small": max(10, px - 2), "font_px_title": round(px * 1.43), "font_px_h1": round(px * 1.6),
    }
    variables = {name: color.qss() for name, color in colors.items()}
    variables.update({name: str(value) for name, value in metrics.items()})
    variables["heading_font_rule"] = f'font-family: "{heading[0]}";' if heading else ""

    palette = {
        "Window": window, "WindowText": text, "Base": panel_solid, "AlternateBase": control_solid, "Text": text,
        "Button": control_solid, "ButtonText": text, "ToolTipBase": panel_solid, "ToolTipText": text, "PlaceholderText": muted,
        "Highlight": accent, "HighlightedText": accent_text, "Link": accent, "LinkVisited": accent.mix(muted, 0.5), "BrightText": WHITE,
    }
    palette_disabled = {"WindowText": colors["disabled"].over(window), "Text": colors["disabled"].over(panel_solid),
                        "ButtonText": colors["disabled"].over(control_solid)}
    return Theme(spec, colors, variables, palette, palette_disabled, pick_families(spec.font_body, installed_fonts), px)


def contrast_table(theme: Theme) -> list[tuple[str, float, float]]:
    k = theme.colors
    ps = k["panel_solid"]
    rows = [
        ("text on panel", contrast(k["text"], ps), TEXT_RATIO),
        ("text on window", contrast(k["text"], k["window"]), TEXT_RATIO),
        ("muted text on panel", contrast(k["muted"], ps), TEXT_RATIO),
        ("muted text on a control", contrast(k["muted"], k["control_hover"].over(ps)), TEXT_RATIO),
        ("text on the selected item", contrast(k["text"], k["accent_soft"].over(ps)), TEXT_RATIO),
        ("text on a text selection", contrast(k["text"], k["selection"].over(k["control_solid"])), TEXT_RATIO),
        ("accent on panel", contrast(k["accent"], ps), TEXT_RATIO),
        ("accent on window", contrast(k["accent"], k["window"]), UI_RATIO),
        ("text on accent button", contrast(k["accent_text"], k["accent"]), TEXT_RATIO),
        ("text on accent button (hover)", contrast(k["accent_text"], k["accent_hover"]), TEXT_RATIO),
        ("text on accent button (pressed)", contrast(k["accent_text"], k["accent_pressed"]), TEXT_RATIO),
    ]
    rows += [(f"{name} text on panel", contrast(k[name], ps), TEXT_RATIO) for name in _STATE_BASE]
    return rows
