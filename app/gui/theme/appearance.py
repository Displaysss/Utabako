from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from app.core.settings import Settings, normalize_hex
from app.gui.theme import tokens
from app.gui.theme.color import parse

THEME_KEYS = frozenset({"theme", "accent", "panel_opacity", "font", "font_size", "auto_light_from", "auto_dark_from",
                        "corner_radius", "density"})
APPEARANCE_KEYS = THEME_KEYS | {"background_image", "background_blur", "background_dim", "background_glows", "page_backgrounds", "animations", "sidebar_side"}
DEFAULTS = Settings()


@dataclass(frozen=True)
class Preset:
    key: str
    label: str
    mode: str
    accent: str
    glows: tuple[str, str, str] | None
    swatch: tuple[str, str]


PRESETS: tuple[Preset, ...] = (
    Preset("miku", "Miku", "dark", "#34d9c8", None, ("#34d9c8", "#ff78aa")),
    Preset("sakura", "Sakura", "light", "#ff78aa", ("#ff78aa", "#ffb3cf", "#c9a7ff"), ("#ff78aa", "#ffd1e1")),
    Preset("midnight", "Midnight", "dark", "#8a7bff", ("#8a7bff", "#3b4bd6", "#1fa7d6"), ("#8a7bff", "#1b2250")),
    Preset("paper", "Paper", "light", "#ffb454", ("#ffb454", "#ffcf8f", "#f0b98d"), ("#ffb454", "#f4efe6")),
)
PRESET_KEYS = tuple(p.key for p in PRESETS)


def preset(key: str) -> Preset:
    for p in PRESETS:
        if p.key == key:
            return p
    raise KeyError(key)


def glows_text(glows: tuple[str, str, str] | None) -> str:
    return ",".join(normalize_hex(g) for g in glows) if glows else ""


def preset_changes(key: str) -> dict[str, str]:
    p = preset(key)
    return {"theme": p.mode, "accent": normalize_hex(p.accent), "background_glows": glows_text(p.glows)}


def matching_preset(settings: Settings) -> str | None:
    for p in PRESETS:
        want = preset_changes(p.key)
        if all(getattr(settings, name) == value for name, value in want.items()):
            return p.key
    return None


def reset_changes() -> dict[str, object]:
    return {name: getattr(DEFAULTS, name) for name in sorted(APPEARANCE_KEYS)}


def glows_of(settings_text: str) -> tuple[str, str, str] | None:
    parts = [x.strip() for x in (settings_text or "").split(",") if x.strip()]
    if len(parts) != 3:
        return None
    try:
        return tuple(parse(x).solid().hex for x in parts)
    except Exception:
        return None


def font_stacks(name: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    _label, body, heading = tokens.FONT_CHOICES.get(name) or tokens.FONT_CHOICES[DEFAULTS.font]
    return body, heading


def spec_from_settings(settings: Settings, mode: str) -> tokens.ThemeSpec:
    body, heading = font_stacks(settings.font)
    opacity = settings.panel_opacity if settings.panel_opacity > 0 else None
    return tokens.ThemeSpec(mode=mode, accent=settings.accent, panel_opacity=opacity, font_px=settings.font_size,
                            radius=settings.corner_radius, density=settings.density,
                            font_body=body, font_heading=heading)


def auto_mode(hour: float, light_from: int, dark_from: int) -> str:
    if light_from == dark_from:
        return "dark"
    if light_from < dark_from:
        return "light" if light_from <= hour < dark_from else "dark"
    return "light" if (hour >= light_from or hour < dark_from) else "dark"


def mode_at(now: dt.datetime, light_from: int, dark_from: int) -> str:
    return auto_mode(now.hour + now.minute / 60, light_from, dark_from)


def next_switch(now: dt.datetime, light_from: int, dark_from: int) -> dt.datetime | None:
    if light_from == dark_from:
        return None
    today = now.replace(minute=0, second=0, microsecond=0)
    candidates = []
    for hour in (light_from, dark_from):
        t = today.replace(hour=hour)
        if t <= now:
            t += dt.timedelta(days=1)
        candidates.append(t)
    return min(candidates)


def seconds_until_switch(now: dt.datetime, light_from: int, dark_from: int) -> float | None:
    when = next_switch(now, light_from, dark_from)
    return None if when is None else max(1.0, (when - now).total_seconds())
