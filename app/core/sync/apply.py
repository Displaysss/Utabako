from __future__ import annotations

import copy
from dataclasses import dataclass

from app.core.models import LyricsDoc
from app.core.sync.protocol import AlignResult

END_SPACING = 3.0


@dataclass
class ApplyStats:
    placed: int = 0
    interpolated: int = 0
    blank: int = 0


def apply_alignment(doc: LyricsDoc, result: AlignResult, *, confidence: float | None = None, label: str = "") -> tuple[LyricsDoc, ApplyStats]:
    out = copy.deepcopy(doc)
    stats = ApplyStats()
    starts: dict[int, float] = {}
    ends: dict[int, float | None] = {}
    for l in result.lines:
        if l.start is not None and 0 <= l.index < len(out.lines) and out.lines[l.index].text.strip():
            starts[l.index], ends[l.index] = float(l.start), l.end
    text_idx = [i for i, l in enumerate(out.lines) if l.text.strip()]
    times: dict[int, float] = {}
    for n, i in enumerate(text_idx):
        if i in starts:
            times[i] = starts[i]
            stats.placed += 1
            continue
        prev = next((j for j in reversed(text_idx[:n]) if j in starts), None)
        nxt = next((j for j in text_idx[n + 1:] if j in starts), None)
        if prev is not None and nxt is not None:
            gap = [j for j in text_idx if prev < j < nxt]
            k = gap.index(i) + 1
            times[i] = starts[prev] + (starts[nxt] - starts[prev]) * k / (len(gap) + 1)
        elif prev is not None:
            times[i] = max(starts[prev], ends.get(prev) or starts[prev]) + END_SPACING * len([j for j in text_idx[:n + 1] if j > prev and j not in starts])
        elif nxt is not None:
            times[i] = max(0.0, starts[nxt] - END_SPACING * len([j for j in text_idx[n:] if j < nxt and j not in starts]))
        else:
            times[i] = 0.0
        stats.interpolated += 1
    final: dict[int, float] = {}
    last = 0.0
    for i in text_idx:
        last = max(times[i], last)
        final[i] = last
    for i, line in enumerate(out.lines):
        if i in final:
            line.t = round(final[i], 3)
            continue
        stats.blank += 1
        before = [j for j in text_idx if j < i]
        after = [j for j in text_idx if j > i]
        floor = final[before[-1]] if before else (final[after[0]] if after else 0.0)
        wanted = (ends.get(before[-1]) or floor) if before else floor
        ceiling = final[after[0]] if after else float("inf")
        line.t = round(max(floor, min(wanted, ceiling)), 3)
    out.synced = True
    out.confidence = confidence
    if label:
        out.source = f"{doc.source}+{label}" if doc.source else label
    return out, stats
