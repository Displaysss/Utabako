from __future__ import annotations

from app.core.lyrics.lrc import doc_to_lrc
from app.core.models import LyricLine, LyricsDoc
from app.gui.lyricsviewlogic import _JAPANESE, Line, build, looks_romaji

BACK_MS = 2000


def editable(lines: list[Line]) -> list[Line]:
    out: list[Line] = []
    for x in lines:
        if not x.original.strip():
            continue
        last = out[-1] if out else None
        if (x.ms is None and last and not last.romaji and _JAPANESE.search(last.original)
                and not _JAPANESE.search(x.original) and looks_romaji(x.original)):
            out[-1] = Line(None, last.original, x.original)
        else:
            out.append(Line(x.ms, x.original, x.romaji, x.translation))
    return out


class TapSync:
    def __init__(self, lines: list[Line]) -> None:
        self.lines = editable(lines)
        stamps = [x.ms for x in self.lines]
        self.times: list[int] = list(stamps) if stamps and None not in stamps else []

    @property
    def complete(self) -> bool:
        return bool(self.lines) and len(self.times) == len(self.lines)

    def stamp(self, ms: int) -> bool:
        if len(self.times) >= len(self.lines) or (self.times and ms <= self.times[-1]):
            return False
        self.times.append(ms)
        return True

    def undo(self) -> int | None:
        if not self.times:
            return None
        return max(0, self.times.pop() - BACK_MS)

    def load(self, text: str) -> bool:
        lines = editable(build(text))
        if lines:
            self.lines = TapSync(lines).lines
            stamps = [x.ms for x in lines]
            self.times[:] = [] if None in stamps else stamps
        return bool(lines)

    def lrc(self) -> str:
        return doc_to_lrc(self.document(), self.mode())

    def move(self, i: int, ms: int) -> None:
        low = self.times[i - 1] + 10 if i else 0
        if i + 1 < len(self.times):
            ms = min(ms, self.times[i + 1] - 10)
        self.times[i] = max(low, ms)

    def shift(self, delta: int) -> None:
        if self.times:
            delta = max(delta, -self.times[0])
            self.times[:] = [t + delta for t in self.times]

    def document(self) -> LyricsDoc:
        lines = [LyricLine(ms / 1000, x.original, x.romaji or None, x.translation or None)
                 for ms, x in zip(self.times, self.lines)]
        return LyricsDoc(lines=lines, synced=True, source="manual")

    def mode(self) -> str:
        if any(x.translation for x in self.lines):
            return "both"
        return "jp_romaji" if any(x.romaji for x in self.lines) else "jp"
