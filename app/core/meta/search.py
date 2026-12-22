from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field, replace

from app.core.lyrics.base import Candidate, TrackQuery
from app.core.lyrics.match import Match, score_candidate, split_credit, title_forms
from app.core.meta import ytm
from app.core.meta.cleanup import clean_artists, parse_title
from app.core.models import TrackMeta, normalize_text

log = logging.getLogger(__name__)

CONFIDENT_SCORE = 0.8
EXACT_DURATION = 3.0
MAX_QUERIES = 3
DEFAULT_LIMIT = 10
_SEPARATORS = (" - ", " – ", " — ", " / ", " ／ ", " | ", "｜", "／")


@dataclass
class SongQuery:

    text: str
    titles: list[str]
    artists: list[str] = field(default_factory=list)
    duration: float | None = None
    free_text: bool = True
    artist_expected: bool = False
    extra_texts: list[str] = field(default_factory=list)

    def track_query(self) -> TrackQuery:
        return TrackQuery(titles=list(self.titles), artists=list(self.artists), duration=self.duration)

    def texts(self, limit: int = MAX_QUERIES) -> list[str]:
        out: list[str] = []
        for t in (self.text, *self.extra_texts):
            t = re.sub(r"\s+", " ", t or "").strip()
            if t and t.casefold() not in {o.casefold() for o in out}:
                out.append(t)
        return out[:limit]


def _dedupe(items) -> list[str]:
    seen, out = set(), []
    for item in items:
        item = re.sub(r"\s+", " ", item or "").strip()
        if item and item.casefold() not in seen:
            seen.add(item.casefold())
            out.append(item)
    return out


def _split_sides(text: str) -> tuple[str, str] | None:
    for sep in _SEPARATORS:
        if sep in text:
            left, right = (s.strip() for s in text.split(sep, 1))
            if left and right:
                return left, right
    return None


def build_query(
    text: str = "",
    *,
    title: str | None = None,
    artists=(),
    aliases=(),
    duration: float | None = None,
) -> SongQuery:
    text = (text or "").strip()
    title = (title or "").strip()
    if not text and not title:
        raise ValueError("nothing to search: give a text or a title")
    given_artists = clean_artists(list(artists or []))
    if title:
        names = _dedupe([title, *aliases])
        first_artist = given_artists[0] if given_artists else ""
        sent = text or f"{first_artist} {title}".strip()
        extra = [f"{n} {first_artist}".strip() for n in names[1:]] + [title]
        return SongQuery(text=sent, titles=names, artists=given_artists, duration=duration, free_text=False,
                         artist_expected=bool(given_artists), extra_texts=extra)
    parsed = parse_title(text)
    found = _dedupe([*parsed.producers, *parsed.artists, *parsed.vocalists]) if (parsed.artists or parsed.vocalists) else []
    titles = [parsed.title or text]
    names = list(given_artists) or found
    sides = _split_sides(text) if not found else None
    if sides:
        titles += list(sides)
        names = names or list(sides)
    titles = _dedupe([*titles, *aliases])
    extra = []
    if sides:
        extra += [sides[1], sides[0]]
    else:
        if parsed.title and parsed.title != text:
            extra.append(parsed.title)
        if names and parsed.title:
            extra.append(f"{names[0]} {parsed.title}")
    for alias in aliases:
        extra.append(f"{alias} {names[0]}" if names else alias)
    return SongQuery(text=text, titles=titles, artists=_dedupe(names) if (given_artists or found) else [],
                     duration=duration, free_text=True, artist_expected=bool(names), extra_texts=extra)


@dataclass
class SearchHit:
    meta: TrackMeta
    match: Match
    position: int
    query_text: str
    duration_diff: float | None = None
    artist_expected: bool = False

    @property
    def reason(self) -> str:
        return self.match.reason

    @property
    def score(self) -> float:
        return self.match.score

    @property
    def accepted(self) -> bool:
        return self.match.accepted

    @property
    def confident(self) -> bool:
        if not self.accepted or self.score < CONFIDENT_SCORE:
            return False
        return not self.artist_expected or (self.match.artist is not None and self.match.artist >= CONFIDENT_SCORE)

    @property
    def exact_length(self) -> bool:
        return self.duration_diff is not None and self.duration_diff <= EXACT_DURATION

    @property
    def badge(self) -> str:
        return {"topic": "Topic", "mv": "MV"}.get(self.meta.source_kind, "Other")

    def to_dict(self) -> dict:
        m = self.match
        return {
            "meta": self.meta.to_dict(), "score": round(m.score, 3), "title_score": round(m.title, 3),
            "artist_score": None if m.artist is None else round(m.artist, 3),
            "duration_diff": None if self.duration_diff is None else round(self.duration_diff, 1),
            "accepted": m.accepted, "confident": self.confident, "reason": m.reason, "position": self.position,
            "query": self.query_text, "badge": self.badge,
        }


@dataclass
class SearchResult:
    query: SongQuery
    hits: list[SearchHit] = field(default_factory=list)
    queries_used: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def accepted(self) -> list[SearchHit]:
        return [h for h in self.hits if h.accepted]

    @property
    def best(self) -> SearchHit | None:
        acc = self.accepted
        return acc[0] if acc else None


def _credit(meta: TrackMeta) -> str:
    return ", ".join(meta.artists)


def _artist_named_in(text: str, credit: str) -> list[str]:
    haystack = f" {normalize_text(text)} "
    found = []
    for form in title_forms(credit):
        for part in (form, *split_credit(form)):
            n = normalize_text(part)
            if len(n) >= 2 and (f" {n} " in haystack or (not n.isascii() and n in haystack)):
                found.append(part)
    return found


def score_hit(query: SongQuery, meta: TrackMeta, position: int, query_text: str) -> SearchHit:
    tq = query.track_query()
    if not tq.artists and query.free_text:
        named = _artist_named_in(query.text, _credit(meta))
        if named:
            tq = replace(tq, artists=named)
    cand = Candidate(provider="ytm", id=meta.video_id or "", title=meta.title, artist=_credit(meta),
                     album=meta.album, duration=meta.duration)
    match = score_candidate(tq, cand, prefer_synced=False)
    diff = None if query.duration is None or meta.duration is None else abs(query.duration - meta.duration)
    return SearchHit(meta, match, position, query_text, diff, artist_expected=query.artist_expected)


MV_BONUS = 0.1


def _sort_key(hit: SearchHit):
    artist = 0.5 if hit.match.artist is None else hit.match.artist
    bonus = MV_BONUS if hit.meta.source_kind == "mv" else 0.0
    return (not hit.accepted, -round(hit.match.score + bonus, 3), -round(artist, 3), hit.position)


def _search(
    backend: ytm.YtmBackend,
    query: SongQuery,
    kind: str,
    limit: int,
    max_queries: int,
) -> SearchResult:
    result = SearchResult(query=query)
    best: dict[str, SearchHit] = {}
    failures = 0
    texts = query.texts(max_queries)
    for text in texts:
        result.queries_used.append(text)
        try:
            rows = ytm.search_songs(backend, text, limit=limit, kind=kind)
        except ytm.YtmError as exc:
            failures += 1
            result.notes.append(f"search '{text}': {exc}")
            continue
        for pos, meta in enumerate(rows, 1):
            if kind == "songs" and meta.source_kind != "topic":
                continue
            hit = score_hit(query, meta, pos, text)
            key = meta.video_id or f"{pos}:{text}"
            if key not in best or _sort_key(hit) < _sort_key(best[key]):
                best[key] = hit
        if any(h.confident for h in best.values()):
            break
    if failures and failures == len(result.queries_used):
        raise ytm.YtmError("; ".join(result.notes))
    result.hits = sorted(best.values(), key=_sort_key)
    return result


def search_topic(backend: ytm.YtmBackend, query: SongQuery, *, limit: int = DEFAULT_LIMIT,
                 max_queries: int = MAX_QUERIES) -> SearchResult:
    return _search(backend, query, "songs", limit, max_queries)


def search_videos(backend: ytm.YtmBackend, query: SongQuery, *, limit: int = DEFAULT_LIMIT,
                  max_queries: int = MAX_QUERIES) -> SearchResult:
    return _search(backend, query, "videos", limit, max_queries)


@dataclass
class FindResult:

    query: SongQuery
    topic: SearchResult
    video: SearchResult | None = None
    chosen: SearchHit | None = None
    overridden: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def hits(self) -> list[SearchHit]:
        every = [*self.topic.hits, *(self.video.hits if self.video else [])]
        return sorted(every, key=lambda h: not h.accepted)

    @property
    def automatic(self) -> SearchHit | None:
        return choose_automatic(self.topic, self.video)

    @property
    def needs_confirmation(self) -> bool:
        return self.chosen is None or (not self.overridden and not self.chosen.confident)

    def pick(self, ref: int | str) -> SearchHit:
        hits = self.hits
        if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit() and len(ref) < 4):
            n = int(ref)
            if not 1 <= n <= len(hits):
                raise KeyError(f"no result number {n} (there are {len(hits)})")
            hit = hits[n - 1]
        else:
            matches = [h for h in hits if h.meta.video_id == ref]
            if not matches:
                raise KeyError(f"video {ref} is not among the results")
            hit = matches[0]
        self.chosen, self.overridden = hit, True
        return hit


def choose_automatic(topic: SearchResult, video: SearchResult | None) -> SearchHit | None:
    topic_hit = topic.best
    video_hit = video.best if video else None
    for hit in (topic_hit, video_hit):
        if hit is not None and hit.confident:
            return hit
    return topic_hit or video_hit


def find_track(
    backend: ytm.YtmBackend,
    query: SongQuery,
    *,
    limit: int = DEFAULT_LIMIT,
    max_queries: int = MAX_QUERIES,
    use_videos: bool = True,
) -> FindResult:
    notes: list[str] = []
    try:
        topic = search_topic(backend, query, limit=limit, max_queries=max_queries)
    except ytm.YtmError as exc:
        if not use_videos:
            raise
        notes.append(f"Topic search failed: {exc}")
        topic = SearchResult(query=query, notes=[str(exc)])
        topic_failed = True
    else:
        topic_failed = False
    video: SearchResult | None = None
    if use_videos and not any(h.confident for h in topic.hits):
        try:
            video = search_videos(backend, query, limit=limit, max_queries=max_queries)
        except ytm.YtmError as exc:
            if topic_failed:
                raise ytm.YtmError(f"{'; '.join(notes)}; video search failed: {exc}") from exc
            notes.append(f"video search failed: {exc}")
    result = FindResult(query=query, topic=topic, video=video, notes=notes)
    result.chosen = result.automatic
    return result
