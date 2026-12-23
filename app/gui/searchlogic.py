from __future__ import annotations

from dataclasses import dataclass

from app.core.meta import links, search, ytm
from app.core.models import normalize_text

MAX_ROWS = 10
MORE_ROWS = 200
ALBUM_ROWS = 200
MAX_ALBUMS = 10
MODES = {"artist": "Artist", "song": "Song", "album": "Album"}


@dataclass(frozen=True)
class Row:
    video_id: str
    title: str
    artist: str
    detail: str
    badge: str
    best: bool
    weak: bool
    more: bool = False
    seconds: float = 0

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
        rows.setdefault(m.video_id, Row(m.video_id, m.title, m.artist_line, detail, h.badge, m.video_id == best, not h.accepted,
                                          seconds=m.duration or 0))
    return list(rows.values())[:MAX_ROWS]


def _plain(text: str) -> str:
    return normalize_text(text) or (text or "").casefold().strip()


def _row(meta, *, weak: bool, more: bool = False) -> Row:
    detail = " · ".join(p for p in (meta.album, length(meta.duration)) if p)
    badge = {"topic": "Topic", "mv": "MV"}.get(meta.source_kind, "Other")
    return Row(meta.video_id, meta.title, meta.artist_line, detail, badge, False, weak, more, meta.duration or 0)


def _by_field(text: str, mode: str, backend) -> list[Row]:
    wanted = _plain(text)
    found = ytm.search_songs(backend, text, limit=MORE_ROWS)
    unique = list({m.video_id: m for m in found}.values())
    value = (lambda m: " ".join(m.artists)) if mode == "artist" else (lambda m: m.title)
    hits = [m for m in unique if wanted in _plain(value(m))]
    if not hits:
        return [_row(m, weak=True) for m in unique]
    return [_row(m, weak=False) for m in hits] + [_row(m, weak=False, more=True) for m in unique if m not in hits]


def _everything(text: str, backend) -> list[Row]:
    best = rows_from(search.find_track(backend, search.build_query(text)))
    seen = {r.video_id for r in best}
    try:
        found = ytm.search_songs(backend, text, limit=MORE_ROWS)
    except ytm.YtmError:
        if not best:
            raise
        found = []
    extra = {m.video_id: m for m in found if m.video_id and m.video_id not in seen}
    return best + [_row(m, weak=False, more=True) for m in extra.values()]


def _album_rows(text: str, backend) -> list[Row]:
    albums = [a for a in backend.search(text, "albums", MAX_ALBUMS * 3) or [] if a.get("browseId")]
    wanted = _plain(text)
    named = [a for a in albums if wanted in _plain(a.get("title") or "")]
    rows: dict[str, Row] = {}
    failure = None
    for entry in (named or albums)[:MAX_ALBUMS]:
        try:
            album = backend.get_album(entry["browseId"]) or {}
        except ytm.YtmError as exc:
            failure = exc
            continue
        title = album.get("title") or entry.get("title")
        for track in album.get("tracks") or []:
            meta = ytm.parse_search_song({**track, "album": title})
            if meta is None:
                continue
            if not track.get("videoType"):
                meta.source_kind = "topic"
            meta.artists = meta.artists or [a["name"] for a in album.get("artists") or [] if a.get("name")]
            rows.setdefault(meta.video_id, _row(meta, weak=not named))
    if failure and not rows:
        raise failure
    return list(rows.values())[:ALBUM_ROWS]


def run_search(text: str, backend=None, mode: str | None = None) -> list[Row]:
    backend = backend or ytm.RealBackend()
    if mode is None:
        return _everything(text, backend)
    if mode == "album":
        return _album_rows(text, backend)
    return _by_field(text, mode, backend)
