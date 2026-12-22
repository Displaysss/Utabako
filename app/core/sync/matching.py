from __future__ import annotations

import difflib
import statistics
import unicodedata
from typing import Iterable, Sequence

from app.core.sync.protocol import AlignedLine

MIN_LINE_RATIO = 0.3
MAX_GAP = 8.0


def fold(text: str) -> str:
    out = []
    for ch in unicodedata.normalize("NFKC", text or "").casefold():
        if unicodedata.category(ch)[0] not in "LNM":
            continue
        code = ord(ch)
        if 0x30A1 <= code <= 0x30F6:
            ch = chr(code - 0x60)
        out.append(ch)
    return "".join(out)


def _script(ch: str) -> str | None:
    c = ord(ch)
    if 0x3040 <= c <= 0x30FF or 0x31F0 <= c <= 0x31FF or 0xFF66 <= c <= 0xFF9F:
        return "kana"
    if 0xAC00 <= c <= 0xD7AF or 0x1100 <= c <= 0x11FF or 0x3130 <= c <= 0x318F:
        return "hangul"
    if 0x4E00 <= c <= 0x9FFF or 0x3400 <= c <= 0x4DBF:
        return "han"
    if 0x0400 <= c <= 0x04FF:
        return "cyrillic"
    if 0x0E00 <= c <= 0x0E7F:
        return "thai"
    if 0x0600 <= c <= 0x06FF:
        return "arabic"
    if 0x0590 <= c <= 0x05FF:
        return "hebrew"
    if 0x0900 <= c <= 0x097F:
        return "devanagari"
    if 0x0370 <= c <= 0x03FF:
        return "greek"
    if ch.isalpha() and c < 0x250:
        return "latin"
    return None


def guess_language(lines: Iterable[str]) -> tuple[str | None, str]:
    counts: dict[str, int] = {}
    for line in lines:
        for ch in unicodedata.normalize("NFKC", line):
            s = _script(ch)
            if s:
                counts[s] = counts.get(s, 0) + 1
    total = sum(counts.values())
    if not total:
        return None, "no letters in the lyrics"
    share = lambda k: counts.get(k, 0) / total
    if share("kana") >= 0.05:
        return "ja", "kana in the lyrics"
    if share("hangul") >= 0.2:
        return "ko", "hangul in the lyrics"
    if share("han") >= 0.5:
        return "zh", "only Chinese characters in the lyrics"
    for script, code in (("cyrillic", "ru"), ("thai", "th"), ("arabic", "ar"), ("hebrew", "he"), ("devanagari", "hi"), ("greek", "el")):
        if share(script) >= 0.5:
            return code, f"{script} script in the lyrics"
    return None, "Latin script: the language is detected from the audio"


def _usable(start: float | None, end: float | None) -> bool:
    return start is not None and (end is None or end > start)


def placed_ratio(lines: Sequence[AlignedLine], expected: int) -> float:
    if expected <= 0:
        return 0.0
    return sum(1 for l in lines if _usable(l.start, l.end)) / expected


def segments_to_lines(segments: Sequence, indexes: Sequence[int], n_lines: int) -> list[AlignedLine] | None:
    segs = list(segments)
    if len(segs) != len(indexes):
        return None
    out = [AlignedLine(i, None) for i in range(n_lines)]
    for seg, i in zip(segs, indexes):
        words = [w for w in (getattr(seg, "words", None) or []) if w.end is not None and w.start is not None and w.end > w.start]
        if words:
            probs = [w.probability for w in words if getattr(w, "probability", None) is not None]
            out[i] = AlignedLine(i, round(float(words[0].start), 3), round(float(words[-1].end), 3),
                                 round(sum(probs) / len(probs), 3) if probs else None)
        elif seg.end is not None and seg.start is not None and seg.end > seg.start and not getattr(seg, "words", None):
            out[i] = AlignedLine(i, round(float(seg.start), 3), round(float(seg.end), 3), None)
    return out


def _densest_group(times: list[tuple[float, float]], max_gap: float = MAX_GAP) -> list[tuple[float, float]]:
    best: list[tuple[float, float]] = []
    run: list[tuple[float, float]] = []
    for t in times:
        if run and t[0] - run[-1][1] > max_gap:
            if len(run) > len(best):
                best = run
            run = []
        run.append(t)
    return run if len(run) > len(best) else best


def match_lines(lines: Sequence[str], words: Sequence[tuple[str, float, float]], min_ratio: float = MIN_LINE_RATIO) -> list[AlignedLine]:
    chars: list[str] = []
    times: list[tuple[float, float]] = []
    for text, start, end in words:
        f = fold(text)
        if not f or start is None or end is None:
            continue
        span = max(float(end) - float(start), 0.0)
        for k, ch in enumerate(f):
            chars.append(ch)
            times.append((float(start) + span * k / len(f), float(start) + span * (k + 1) / len(f)))
    out = [AlignedLine(i, None) for i in range(len(lines))]
    lyric, spans = [], {}
    for i, line in enumerate(lines):
        f = fold(line)
        if f:
            spans[i] = (len(lyric), len(lyric) + len(f))
            lyric.extend(f)
    if not chars or not lyric:
        return out
    sm = difflib.SequenceMatcher(None, lyric, chars, autojunk=False)
    where: dict[int, int] = {}
    for a, b, size in sm.get_matching_blocks():
        for k in range(size):
            where[a + k] = b + k
    for i, (s, e) in spans.items():
        hits = [where[j] for j in range(s, e) if j in where]
        need = max(1 if e - s == 1 else 2, int(min_ratio * (e - s) + 0.999))
        if len(hits) < need:
            continue
        group = _densest_group([times[h] for h in hits])
        if len(group) < need:
            continue
        start, end = group[0][0], group[-1][1]
        if end <= start:
            continue
        out[i] = AlignedLine(i, round(start, 3), round(end, 3), round(len(group) / (e - s), 3))
    return out


def median_gap(lines: Sequence[AlignedLine]) -> float | None:
    starts = [l.start for l in lines if l.start is not None]
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    return statistics.median(gaps) if gaps else None
