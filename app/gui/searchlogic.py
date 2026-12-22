from __future__ import annotations

from dataclasses import dataclass

from app.core.meta import links, search, ytm

MAX_ROWS = 10


@dataclass(frozen=True)
class Row:
    video_id: str
    title: str
    artist: str
    detail: str
    badge: str
    best: bool
    weak: bool

    @property
    def link(self) -> str:
        return f"https://music.youtube.com/watch?v={self.video_id}"


def is_search(text: str) -> bool:
    return links.parse_link(text).kind == "text"


def length(seconds: float | None) -> str:
    if not seconds:
        return ""
    minutes, secs = divmod(int(round(seconds)), 60)
    return f"{minutes}:{secs:02d}"


def rows_from(found) -> list[Row]:
    hits = [h for h in found.hits if h.meta.video_id]
    hits = [h for h in hits if h.accepted] or hits
    best = found.chosen.meta.video_id if found.chosen else None
    rows: dict[str, Row] = {}
    for h in sorted(hits, key=lambda h: h.meta.video_id != best):
        m = h.meta
        detail = " · ".join(p for p in (m.album, length(m.duration)) if p)
        rows.setdefault(m.video_id, Row(m.video_id, m.title, m.artist_line, detail, h.badge, m.video_id == best, not h.accepted))
    return list(rows.values())[:MAX_ROWS]


def run_search(text: str, backend=None) -> list[Row]:
    return rows_from(search.find_track(backend or ytm.RealBackend(), search.build_query(text)))
