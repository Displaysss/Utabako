from __future__ import annotations

import logging
import sys

log = logging.getLogger(__name__)

PAGE_FADE_MS = 140
NAV_SLIDE_MS = 180
HOVER_MS = 120
PROGRESS_MS = 220

SPI_GETCLIENTAREAANIMATION = 0x1042


def system_allows_animation() -> bool:
    if sys.platform != "win32":
        return True
    try:
        import ctypes

        flag = ctypes.c_int(1)
        ok = ctypes.windll.user32.SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(flag), 0)
        return bool(flag.value) if ok else True
    except Exception as exc:
        log.debug("could not read the animation setting of Windows: %s", exc)
        return True


def resolve(setting: str, system_allows: bool) -> bool:
    if setting == "on":
        return True
    if setting == "off":
        return False
    return bool(system_allows)


def enabled(setting: str) -> bool:
    if setting in ("on", "off"):
        return resolve(setting, True)
    return resolve(setting, system_allows_animation())


HOVER_ALPHA = 18
PRESS_ALPHA = 34


def veil_alpha(level: float) -> int:
    level = max(0.0, min(2.0, level))
    return round(HOVER_ALPHA * min(level, 1.0) + (PRESS_ALPHA - HOVER_ALPHA) * max(0.0, level - 1.0))


def target_level(*, enabled: bool, hovered: bool, pressed: bool) -> float:
    if not enabled:
        return 0.0
    return 2.0 if pressed else 1.0 if hovered else 0.0
