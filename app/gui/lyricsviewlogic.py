from __future__ import annotations

import bisect
import re
from dataclasses import dataclass

from app.core.lyrics.lrc import parse_lrc

_JAPANESE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
_SYLLABLES = re.compile(r"(?:(?:ch|sh|ts|[kgszjtdnhbpmyrwfv]y?)?[aeiouāīūēōâîûêô]|n'?|([kstpgc])(?=\1|ch))+")


@dataclass
class Line:
    ms: int | None
    original: str
    romaji: str = ""
    translation: str = ""


def looks_romaji(text: str) -> bool:
    words = re.findall(r"[a-zāīūēōâîûêô']+", text.casefold())
    return bool(words) and sum(bool(_SYLLABLES.fullmatch(w)) for w in words) / len(words) >= 0.7


def build(lyrics: str | None, synced: list[tuple[str, int]] | None = None) -> list[Line]:
    doc = parse_lrc(lyrics or "")
    pairs = [(None if x.t is None else round(x.t * 1000), x.text) for x in doc.lines]
    if not doc.synced and synced:
        pairs = [(ms, text.strip()) for text, ms in sorted(synced, key=lambda s: s[1])]
    out: list[Line] = []
    for ms, text in pairs:
        last = out[-1] if out else None
        if last and ms is not None and last.ms == ms and text and _JAPANESE.search(last.original) and not _JAPANESE.search(text):
            if not last.romaji and not last.translation and looks_romaji(text):
                last.romaji = text
                continue
            if not last.translation:
                last.translation = text
                continue
        out.append(Line(ms, text))
    return out


def current_index(lines: list[Line], ms: int) -> int:
    times = [x.ms for x in lines if x.ms is not None]
    if len(times) != len(lines):
        return -1
    return bisect.bisect_right(times, ms) - 1
