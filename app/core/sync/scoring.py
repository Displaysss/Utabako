from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from app.core.sync.protocol import AlignResult

REVIEW_CONFIDENCE = 0.7
FALLBACK_CAP = 0.65
NEUTRAL_LINE_SCORE = 0.6
MIN_LINE_SECONDS, MAX_LINE_SECONDS = 0.3, 30.0
MAX_CHARS_PER_SECOND = 35.0
LONG_GAP_SECONDS = 60.0


@dataclass
class SyncScore:
    confidence: float
    needs_review: bool
    coverage: float
    line_score: float
    plausibility: float
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"confidence": self.confidence, "needs_review": self.needs_review, "coverage": round(self.coverage, 3),
                "line_score": round(self.line_score, 3), "plausibility": round(self.plausibility, 3), "reasons": list(self.reasons)}


def score_alignment(lines: Sequence[str], result: AlignResult, *, min_confidence: float = REVIEW_CONFIDENCE) -> SyncScore:
    reasons: list[str] = []
    wanted = [i for i, t in enumerate(lines) if t.strip()]
    by_index = {l.index: l for l in result.lines}
    placed = [by_index[i] for i in wanted if i in by_index and by_index[i].start is not None]
    coverage = len(placed) / len(wanted) if wanted else 0.0
    if not wanted:
        reasons.append("there are no lyric lines")
    elif coverage < 1.0:
        reasons.append(f"{len(wanted) - len(placed)} of {len(wanted)} lines could not be placed")

    scores = [l.score for l in placed if l.score is not None]
    line_score = sum(scores) / len(scores) if scores else NEUTRAL_LINE_SCORE
    if scores and line_score < 0.5:
        reasons.append(f"the engine is unsure about the words (mean score {line_score:.2f})")

    ok_len = ok_speed = 0
    for n, l in enumerate(placed):
        nxt = placed[n + 1].start if n + 1 < len(placed) else None
        end = l.end if l.end is not None else nxt
        length = (end - l.start) if end is not None else None
        if length is None:
            ok_len += 1
            ok_speed += 1
            continue
        if MIN_LINE_SECONDS <= length <= MAX_LINE_SECONDS:
            ok_len += 1
        speed = len(lines[l.index].replace(" ", "")) / length if length > 0 else float("inf")
        if speed <= MAX_CHARS_PER_SECOND:
            ok_speed += 1
    count = max(len(placed), 1)
    plausibility = 0.5 * ok_len / count + 0.5 * ok_speed / count
    if placed and ok_len / count < 0.8:
        reasons.append(f"{count - ok_len} lines have an odd length (under {MIN_LINE_SECONDS} s or over {MAX_LINE_SECONDS:.0f} s)")
    if placed and ok_speed / count < 0.8:
        reasons.append(f"{count - ok_speed} lines are too fast to sing (over {MAX_CHARS_PER_SECOND:.0f} characters per second)")

    starts = [l.start for l in placed]
    ordered = all(a <= b for a, b in zip(starts, starts[1:]))
    if not ordered:
        plausibility -= 0.3
        reasons.append("the line times go backwards")
    if result.duration:
        outside = sum(1 for l in placed if l.start < 0 or l.start > result.duration + 3 or (l.end is not None and l.end > result.duration + 3))
        if outside:
            plausibility -= 0.2
            reasons.append(f"{outside} lines lie outside the song ({result.duration:.0f} s)")
    gaps = sum(1 for a, b in zip(starts, starts[1:]) if b - a > LONG_GAP_SECONDS)
    if gaps:
        reasons.append(f"{gaps} gap(s) of over {LONG_GAP_SECONDS:.0f} s between lines (an instrumental, or a misplaced line)")
    plausibility = min(1.0, max(0.0, plausibility))

    confidence = coverage * (0.5 * line_score + 0.5 * plausibility)
    fallback = result.engine.endswith("+fallback")
    if fallback:
        confidence = min(confidence, FALLBACK_CAP)
        reasons.append("the times come from matching a transcript, not from aligning the lyrics")
    confidence = round(min(1.0, max(0.0, confidence)), 3)
    needs_review = confidence < min_confidence or coverage < 0.8 or not ordered or fallback
    return SyncScore(confidence, needs_review, coverage, line_score, plausibility, reasons)
