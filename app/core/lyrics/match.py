from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from app.core.lyrics.base import Candidate, TrackQuery
import unicodedata

from app.core.models import normalize_text

W_TITLE, W_ARTIST, W_DURATION = 0.55, 0.30, 0.15
MIN_TITLE = 0.6
MIN_SCORE = 0.6
MAX_DURATION_DIFF = 25.0
SYNCED_BONUS = 0.05
VERSION_PENALTY = 0.25

_SPLIT = re.compile(r"\s*(?:\bfeat\.?|\bft\.?|\bfeaturing\b|\bwith\b|&|×|／|/|,|、|;|\bx\b)\s*", re.I)
VERSION_WORDS = (
    "instrumental", "karaoke", "off vocal", "offvocal", "cover", "remix", "live", "acoustic",
    "tv size", "short ver", "オフボーカル", "カラオケ", "インスト", "歌ってみた", "弾いてみた",
)


def split_credit(credit: str) -> list[str]:
    return [p.strip() for p in _SPLIT.split(credit or "") if p.strip()]


def text_similarity(a: str, b: str) -> float:
    na, nb = normalize_text(a), normalize_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    best = SequenceMatcher(None, na, nb).ratio()
    sort_a, sort_b = " ".join(sorted(na.split())), " ".join(sorted(nb.split()))
    best = max(best, SequenceMatcher(None, sort_a, sort_b).ratio())
    short, long_ = sorted((na, nb), key=len)
    if len(short) >= 3 and f" {short} " in f" {long_} ":
        best = max(best, 0.9)
    return best


_BRACKET_INNER = re.compile(r"[\[\(\{【（［｛「『<＜]([^\]\)\}】）］｝」』>＞]*)[\]\)\}】）］｝」』>＞]")


def title_forms(title: str) -> list[str]:
    forms = [title]
    for inner in _BRACKET_INNER.findall(title or ""):
        if len(inner.strip()) >= 3:
            forms.append(inner.strip())
    return forms


def title_score(titles: list[str], candidate_title: str, alt_titles=()) -> float:
    cand_forms = [f for t in (candidate_title, *alt_titles) for f in title_forms(t)]
    return max(
        (text_similarity(f, c) for t in titles for f in title_forms(t) for c in cand_forms),
        default=0.0,
    )


GENERIC_ARTISTS = {"various artists", "various", "va", "unknown", "unknown artist", "unknown artists", "n a"}


def artist_score(artists: list[str], candidate_artist: str) -> float | None:
    if not artists or not candidate_artist.strip():
        return None
    if normalize_text(candidate_artist) in GENERIC_ARTISTS:
        return None
    parts = []
    for form in title_forms(candidate_artist):
        parts += [form, *split_credit(form)]
    return max(text_similarity(a, p) for a in artists for p in parts)


def duration_diff(query: float | None, candidate: float | None) -> float | None:
    if query is None or candidate is None:
        return None
    return abs(query - candidate)


def duration_score(diff: float | None) -> float | None:
    if diff is None:
        return None
    for limit, score in ((2, 1.0), (5, 0.7), (10, 0.35), (20, 0.1)):
        if diff <= limit:
            return score
    return 0.0


def _loose(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold()
    return re.sub(r"[^\w]+", " ", text).strip()


def _has_word(loose: str, word: str) -> bool:
    w = _loose(word)
    if not w:
        return False
    return (f" {w} " in f" {loose} ") if w.isascii() else (w in loose)


def version_penalty(titles: list[str], candidate_title: str) -> float:
    cand = _loose(candidate_title)
    wanted = [_loose(t) for t in titles]
    hits = sum(
        1 for w in VERSION_WORDS
        if _has_word(cand, w) and not any(_has_word(t, w) for t in wanted)
    )
    return min(hits * VERSION_PENALTY, 2 * VERSION_PENALTY)


@dataclass
class Match:
    candidate: Candidate
    score: float
    rank_score: float
    title: float
    artist: float | None
    duration: float | None
    penalty: float
    accepted: bool
    reason: str = ""


def score_candidate(
    query: TrackQuery,
    cand: Candidate,
    *,
    min_score: float = MIN_SCORE,
    min_title: float = MIN_TITLE,
    max_duration_diff: float = MAX_DURATION_DIFF,
    prefer_synced: bool = True,
) -> Match:
    t = title_score(query.titles, cand.title, (cand.extra or {}).get("names") or ())
    a = artist_score(query.artists, cand.artist)
    diff = duration_diff(query.duration, cand.duration)
    d = duration_score(diff)
    parts = [(W_TITLE, t)]
    if a is not None:
        parts.append((W_ARTIST, a))
    if d is not None:
        parts.append((W_DURATION, d))
    total_w = sum(w for w, _ in parts)
    base = sum(w * v for w, v in parts) / total_w
    penalty = version_penalty(query.titles, cand.title)
    score = max(0.0, min(1.0, base - penalty))
    reason = ""
    if t < min_title:
        reason = f"title too different ({t:.2f})"
    elif diff is not None and diff > max_duration_diff:
        reason = f"duration differs by {diff:.0f}s"
    elif score < min_score:
        reason = f"score {score:.2f} below {min_score:.2f}"
    bonus = SYNCED_BONUS if (prefer_synced and cand.synced) else 0.0
    return Match(cand, score, score + bonus, t, a, d, penalty, accepted=not reason, reason=reason)


def rank(
    query: TrackQuery,
    candidates: list[Candidate],
    *,
    priorities: dict[str, int] | None = None,
    include_rejected: bool = False,
    **kw,
) -> list[Match]:
    priorities = priorities or {}
    matches = [score_candidate(query, c, **kw) for c in candidates]
    order = {id(m): i for i, m in enumerate(matches)}
    matches.sort(
        key=lambda m: (
            not m.accepted,
            -round(m.rank_score, 3),
            priorities.get(m.candidate.provider, 100),
            order[id(m)],
        )
    )
    return matches if include_rejected else [m for m in matches if m.accepted]
