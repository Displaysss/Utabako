from __future__ import annotations

from app.gui.lyricsviewlogic import Line, current_index

SIZE_NAMES = ("pill", "square", "tall")

PRESETS: tuple[dict, ...] = (
    {"window": (500, 148), "disc": (14, 14, 68, 68), "names": (94, 27, 148, 42), "lyric": (16, 86, 468, 20),
     "controls": (250, 24, 148, 48), "up": (16, 113, 468, 32), "resize": (406, 28, 40, 40), "full": (450, 28, 40, 40),
     "font": 15, "centre": 0.0, "more": 0.0, "then": 0.0},
    {"window": (340, 400), "disc": (114, 20, 112, 112), "names": (20, 142, 300, 42), "lyric": (20, 190, 300, 68),
     "controls": (96, 270, 148, 48), "up": (20, 334, 300, 32), "resize": (288, 12, 40, 40), "full": (12, 12, 40, 40),
     "font": 20, "centre": 1.0, "more": 1.0, "then": 0.0},
    {"window": (380, 580), "disc": (90, 56, 200, 200), "names": (20, 268, 340, 42), "lyric": (20, 324, 340, 68),
     "controls": (116, 420, 148, 48), "up": (20, 490, 340, 64), "resize": (328, 10, 40, 40), "full": (12, 10, 40, 40),
     "font": 22, "centre": 1.0, "more": 1.0, "then": 1.0},
)


def blend(start: dict, end: dict, t: float) -> dict:
    out = {}
    for key, goal in end.items():
        was = start[key]
        if isinstance(goal, tuple):
            out[key] = tuple(a + (b - a) * t for a, b in zip(was, goal))
        else:
            out[key] = was + (goal - was) * t
    return out


def lyric_for(lines: list[Line], ms: int) -> tuple[str, str, str]:
    if not lines:
        return "No lyrics for this song", "", ""
    if any(line.ms is None for line in lines):
        return "These lyrics have no timing", "", ""
    index = max(0, current_index(lines, ms))
    line = lines[index]
    return line.original or "♪", line.romaji, line.translation
