from __future__ import annotations

import logging
from dataclasses import dataclass, field

from app.core.meta import links, search as sr, ytm
from app.core.meta.cleanup import clean_artists, parse_title
from app.core.models import TrackMeta

log = logging.getLogger(__name__)

SWITCH_MAX_DIFF = 12.0
SWITCH_MAX_DIFF_NO_ARTIST = sr.EXACT_DURATION


@dataclass
class Resolution:
    video_id: str
    original: TrackMeta
    final: TrackMeta
    switched: bool = False
    reason: str = ""
    topic: sr.SearchHit | None = None
    alternatives: list[sr.SearchHit] = field(default_factory=list)
    needs_confirmation: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def badge(self) -> str:
        return {"topic": "Topic", "mv": "MV"}.get(self.final.source_kind, "Other")

    def to_dict(self) -> dict:
        return {
            "video_id": self.video_id, "badge": self.badge, "switched": self.switched, "reason": self.reason,
            "needs_confirmation": self.needs_confirmation, "original": self.original.to_dict(), "final": self.final.to_dict(),
            "topic": None if self.topic is None else self.topic.to_dict(),
            "alternatives": [h.to_dict() for h in self.alternatives], "notes": list(self.notes),
        }


def query_for(meta: TrackMeta) -> tuple[sr.SongQuery, list[str], list[str]]:
    channel = (meta.artists[0] if meta.artists else None) if meta.source_kind == "mv" else None
    parsed = parse_title(meta.title, channel)
    artists = clean_artists([*(meta.artists if meta.source_kind == "mv" else []), *parsed.artists])
    query = sr.build_query(title=parsed.title or meta.title, artists=artists, duration=meta.duration)
    return query, parsed.producers, parsed.vocalists


def safe_to_switch(query: sr.SongQuery, hit: sr.SearchHit) -> tuple[bool, str]:
    if not hit.accepted:
        return False, hit.reason or "not accepted"
    if not hit.confident:
        need = "the artist could not be confirmed" if query.artist_expected and (hit.match.artist is None or hit.match.artist < sr.CONFIDENT_SCORE) \
            else f"score {hit.score:.2f} is below {sr.CONFIDENT_SCORE:.2f}"
        return False, need
    diff = hit.duration_diff
    if diff is not None and diff > SWITCH_MAX_DIFF:
        return False, f"length differs by {diff:.0f} s"
    if not query.artist_expected and (diff is None or diff > SWITCH_MAX_DIFF_NO_ARTIST):
        return False, "the video names no artist, so the length must match exactly"
    return True, "confident match"


def _full_details(backend: ytm.YtmBackend, hit: sr.SearchHit, notes: list[str]) -> TrackMeta:
    try:
        meta, more = ytm.track_details(backend, hit.meta.video_id)
        notes.extend(f"Topic details: {n}" for n in more)
        if meta is not None:
            return meta
    except ytm.YtmError as exc:
        notes.append(f"Topic details failed: {exc}")
    return hit.meta


def _carry_credits(final: TrackMeta, original: TrackMeta, producers: list[str], vocalists: list[str]) -> None:
    final.producers = final.producers or list(original.producers) or list(producers)
    final.vocalists = final.vocalists or list(original.vocalists) or list(vocalists)


def resolve_video(
    backend: ytm.YtmBackend,
    ref: str,
    *,
    prefer_topic: bool = True,
    limit: int = sr.DEFAULT_LIMIT,
    max_queries: int = sr.MAX_QUERIES,
) -> Resolution:
    link = links.parse_link(ref)
    if link.kind != "video" or not link.video_id:
        raise ValueError(f"not a video link: {ref!r}")
    original, notes = ytm.track_details(backend, link.video_id)
    if original is None:
        raise ytm.YtmError(f"nothing found for {link.video_id}: {'; '.join(notes)}")
    notes = [n for n in notes if not n.startswith("no album on this video")]
    res = Resolution(video_id=link.video_id, original=original, final=original, notes=notes)
    if original.source_kind == "topic":
        res.reason = "already a Topic track"
        return res
    query, producers, vocalists = query_for(original)
    _carry_credits(original, original, producers, vocalists)
    if not prefer_topic:
        res.reason = "prefer Topic is off: the video is kept"
        return res
    try:
        found = sr.search_topic(backend, query, limit=limit, max_queries=max_queries)
    except ytm.YtmError as exc:
        res.notes.append(f"Topic search failed: {exc}")
        res.reason = "the Topic search failed: the video is kept"
        return res
    res.notes.extend(found.notes)
    best = found.best
    res.alternatives = [h for h in found.accepted if h is not best]
    if best is None:
        res.reason = "no Topic track matches: the video is kept"
        return res
    res.topic = best
    ok, why = safe_to_switch(query, best)
    if not ok:
        res.needs_confirmation = True
        res.reason = f"a Topic track was found ({best.meta.video_id}) but {why}: the video is kept, ask the user"
        return res
    res.final = _full_details(backend, best, res.notes)
    _carry_credits(res.final, original, producers, vocalists)
    res.switched = True
    was = "music video" if original.source_kind == "mv" else "upload"
    res.reason = f"Topic track {best.meta.video_id} used instead of the {was} (score {best.score:.2f})"
    return res


def use_candidate(backend: ytm.YtmBackend, res: Resolution, ref: int | str) -> Resolution:
    pool = [h for h in [res.topic, *res.alternatives] if h is not None]
    if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit() and len(ref) < 4):
        n = int(ref)
        if not 1 <= n <= len(pool):
            raise KeyError(f"no candidate number {n} (there are {len(pool)})")
        hit = pool[n - 1]
    else:
        found = [h for h in pool if h.meta.video_id == ref]
        if not found:
            raise KeyError(f"{ref} is not one of the Topic candidates")
        hit = found[0]
    res.final = _full_details(backend, hit, res.notes)
    _carry_credits(res.final, res.original, res.original.producers, res.original.vocalists)
    res.switched, res.needs_confirmation = True, False
    res.reason = f"Topic track {hit.meta.video_id} chosen by the user"
    return res


def keep_original(res: Resolution) -> Resolution:
    res.final, res.switched, res.needs_confirmation = res.original, False, False
    res.reason = "the pasted video was kept by the user"
    return res
