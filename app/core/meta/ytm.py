from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any, Protocol

from app.core.models import TrackMeta

log = logging.getLogger(__name__)


class YtmError(Exception):
    pass


class YtmBackend(Protocol):
    def search(self, query: str, filter: str | None = None, limit: int = 10) -> list[dict]: ...
    def get_song(self, video_id: str) -> dict: ...
    def get_watch_playlist(self, video_id: str, limit: int = 1) -> dict: ...
    def get_album(self, browse_id: str) -> dict: ...


class RealBackend:

    def __init__(self, location: str = "") -> None:
        self._api = None
        self._location = location

    def _client(self):
        if self._api is None:
            try:
                from ytmusicapi import YTMusic
            except ImportError as exc:
                raise YtmError("ytmusicapi is not installed: pip install ytmusicapi") from exc
            self._api = YTMusic(location=self._location)
        return self._api

    def _call(self, name: str, *args, **kwargs):
        try:
            return getattr(self._client(), name)(*args, **kwargs)
        except YtmError:
            raise
        except Exception as exc:
            raise YtmError(f"{name} failed: {exc}") from exc

    def search(self, query, filter=None, limit=10):
        return self._call("search", query, filter=filter, limit=limit)

    def get_song(self, video_id):
        return self._call("get_song", video_id)

    def get_watch_playlist(self, video_id, limit=1):
        return self._call("get_watch_playlist", videoId=video_id, limit=limit)

    def get_album(self, browse_id):
        return self._call("get_album", browse_id)

    def get_explore(self):
        return self._call("get_explore")

    def get_charts(self, country):
        return self._call("get_charts", country)

    def get_playlist(self, playlist_id, limit=20):
        return self._call("get_playlist", playlist_id, limit=limit)


def _call_key(method: str, args: dict) -> str:
    return hashlib.sha1(json.dumps([method, args], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]


class RecordingBackend:

    def __init__(self, inner: YtmBackend, folder: str | Path) -> None:
        self.inner, self.folder, self.n = inner, Path(folder), 0
        self.folder.mkdir(parents=True, exist_ok=True)

    def _rec(self, method: str, args: dict, fn):
        try:
            result = fn()
            record = {"method": method, "args": args, "result": result}
        except YtmError as exc:
            record = {"method": method, "args": args, "error": str(exc)}
            result = None
        self.n += 1
        (self.folder / f"{self.n:03d}_{method}_{_call_key(method, args)}.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        if "error" in record:
            raise YtmError(record["error"])
        return result

    def search(self, query, filter=None, limit=10):
        return self._rec("search", {"query": query, "filter": filter, "limit": limit}, lambda: self.inner.search(query, filter, limit))

    def get_song(self, video_id):
        return self._rec("get_song", {"video_id": video_id}, lambda: self.inner.get_song(video_id))

    def get_watch_playlist(self, video_id, limit=1):
        return self._rec("get_watch_playlist", {"video_id": video_id, "limit": limit},
                         lambda: self.inner.get_watch_playlist(video_id, limit))

    def get_album(self, browse_id):
        return self._rec("get_album", {"browse_id": browse_id}, lambda: self.inner.get_album(browse_id))


class ReplayBackend:

    def __init__(self, folder: str | Path) -> None:
        self.misses: list[str] = []
        self._by_key: dict[str, dict] = {}
        for path in sorted(Path(folder).glob("*.json")):
            rec = json.loads(path.read_text(encoding="utf-8"))
            if "method" in rec:
                self._by_key[_call_key(rec["method"], rec["args"])] = rec

    def __len__(self) -> int:
        return len(self._by_key)

    def _get(self, method: str, args: dict):
        rec = self._by_key.get(_call_key(method, args))
        if rec is None:
            self.misses.append(f"{method} {args}")
            raise YtmError(f"not recorded: {method} {args}")
        if "error" in rec:
            raise YtmError(rec["error"])
        return rec["result"]

    def search(self, query, filter=None, limit=10):
        return self._get("search", {"query": query, "filter": filter, "limit": limit})

    def get_song(self, video_id):
        return self._get("get_song", {"video_id": video_id})

    def get_watch_playlist(self, video_id, limit=1):
        return self._get("get_watch_playlist", {"video_id": video_id, "limit": limit})

    def get_album(self, browse_id):
        return self._get("get_album", {"browse_id": browse_id})


_VIDEO_TYPES = {
    "MUSIC_VIDEO_TYPE_ATV": "topic",
    "MUSIC_VIDEO_TYPE_OMV": "mv",
    "MUSIC_VIDEO_TYPE_OFFICIAL_SOURCE_MUSIC": "other",
    "MUSIC_VIDEO_TYPE_UGC": "other",
}


def source_kind(video_type: str | None) -> str:
    return _VIDEO_TYPES.get(video_type or "", "other")


def parse_duration(value: Any) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if re.fullmatch(r"\d+", text):
        return float(text)
    parts = text.split(":")
    if all(p.isdigit() for p in parts) and 2 <= len(parts) <= 3:
        secs = 0
        for p in parts:
            secs = secs * 60 + int(p)
        return float(secs)
    return None


def video_id_from(text: str) -> str:
    from app.core.meta.links import parse_link

    link = parse_link(text)
    return link.video_id or (text or "").strip()


def parse_year(value: Any) -> int | None:
    m = re.search(r"\b(19|20)\d{2}\b", str(value or ""))
    return int(m.group(0)) if m else None


def _names(items: Any) -> list[str]:
    if isinstance(items, str):
        items = [items]
    out = []
    for it in items or []:
        name = it.get("name") if isinstance(it, dict) else it
        if isinstance(name, str) and name.strip() and name.strip() not in out:
            out.append(name.strip())
    return out


def best_thumbnail(thumbs: Any) -> str | None:
    best, best_area = None, -1
    for t in thumbs or []:
        if isinstance(t, dict) and t.get("url"):
            area = int(t.get("width") or 0) * int(t.get("height") or 0)
            if area > best_area:
                best, best_area = t["url"], area
    return best


def _id_of(item: Any) -> str | None:
    return item.get("id") if isinstance(item, dict) else None


def _name_of(item: Any) -> str | None:
    return item.get("name") if isinstance(item, dict) else (item if isinstance(item, str) else None)


def parse_search_song(item: dict) -> TrackMeta | None:
    vid = item.get("videoId")
    if not vid or not item.get("title"):
        return None
    artists = _names(item.get("artists")) or _names(item.get("artist"))
    album = item.get("album")
    return TrackMeta(
        title=item["title"].strip(),
        artists=artists,
        album=(_name_of(album) or None),
        album_id=_id_of(album),
        year=parse_year(item.get("year")),
        duration=parse_duration(item.get("duration_seconds") or item.get("duration")),
        video_id=vid,
        source_kind=source_kind(item.get("videoType")),
        cover_url=best_thumbnail(item.get("thumbnails")),
    )


def parse_watch_track(track: dict) -> TrackMeta | None:
    vid = track.get("videoId")
    if not vid:
        return None
    album = track.get("album")
    return TrackMeta(
        title=(track.get("title") or "").strip(),
        artists=_names(track.get("artists")),
        album=(_name_of(album) or None),
        album_id=_id_of(album),
        year=parse_year(track.get("year")),
        duration=parse_duration(track.get("length") or track.get("duration_seconds")),
        video_id=vid,
        source_kind=source_kind(track.get("videoType")),
        cover_url=best_thumbnail(track.get("thumbnail") or track.get("thumbnails")),
    )


def parse_song(data: dict) -> TrackMeta | None:
    vd = (data or {}).get("videoDetails") or {}
    vid = vd.get("videoId")
    if not vid:
        return None
    return TrackMeta(
        title=(vd.get("title") or "").strip(),
        artists=_names(vd.get("author")),
        duration=parse_duration(vd.get("lengthSeconds")),
        video_id=vid,
        source_kind=source_kind(vd.get("musicVideoType")),
        cover_url=best_thumbnail((vd.get("thumbnail") or {}).get("thumbnails")),
    )


def _album_rows(rows: Any) -> list[dict]:
    albums = {}
    for row in rows or []:
        if isinstance(row, dict) and row.get("browseId") and row.get("title"):
            parts = (row.get("type"), str(row.get("year") or ""))
            albums.setdefault(row["browseId"], {
                "id": row["browseId"], "title": row["title"].strip(), "artist": ", ".join(_names(row.get("artists"))),
                "detail": " · ".join(p for p in parts if p), "cover": best_thumbnail(row.get("thumbnails")) or ""})
    return list(albums.values())


def search_albums(backend: YtmBackend, query: str, *, limit: int = 20) -> list[dict]:
    return _album_rows(backend.search(query, "albums", limit))


def new_releases(explore: dict) -> list[dict]:
    return _album_rows(explore.get("new_releases"))


def _songs(rows: Any) -> list[TrackMeta]:
    playable = [r for r in rows or [] if isinstance(r, dict) and r.get("videoType") != "MUSIC_VIDEO_TYPE_PODCAST_EPISODE"]
    return [meta for meta in map(parse_search_song, playable) if meta]


def top_songs(backend, explore: dict, country: str) -> list[TrackMeta]:
    for name in ("top_songs", "trending"):
        found = _songs((explore.get(name) or {}).get("items"))
        if found:
            return found[:20]
    charts = (backend.get_charts(country) or {}).get("videos") or []
    if not charts:
        return []
    return _songs((backend.get_playlist(charts[0]["playlistId"], limit=20) or {}).get("tracks"))[:20]


def album_tracks(backend: YtmBackend, browse_id: str) -> list[TrackMeta]:
    album = backend.get_album(browse_id) or {}
    cover = best_thumbnail(album.get("thumbnails"))
    out = []
    for row in album.get("tracks") or []:
        meta = parse_search_song(row) if row.get("isAvailable", True) else None
        if meta:
            meta.album = album.get("title") or meta.album
            meta.artists = meta.artists or _names(album.get("artists"))
            meta.cover_url = meta.cover_url or cover
            out.append(meta)
    return out


def find_album_track(album: dict, video_id: str | None, title: str | None = None) -> dict | None:
    tracks = (album or {}).get("tracks") or []
    for t in tracks:
        if video_id and t.get("videoId") == video_id:
            return t
    if title:
        same = [t for t in tracks if (t.get("title") or "").strip().lower() == title.strip().lower()]
        if len(same) == 1:
            return same[0]
    return None


def apply_album(meta: TrackMeta, album: dict) -> TrackMeta:
    if not album:
        return meta
    entry = find_album_track(album, meta.video_id, meta.title)
    meta.album = album.get("title") or meta.album
    meta.year = parse_year(album.get("year")) or meta.year
    meta.album_type = album.get("type") or meta.album_type
    total = album.get("trackCount") or len(album.get("tracks") or []) or None
    meta.track_total = int(total) if total else meta.track_total
    if entry:
        no = entry.get("trackNumber")
        meta.track_no = int(no) if isinstance(no, int) or (isinstance(no, str) and no.isdigit()) else meta.track_no
    album_artists = _names(album.get("artists"))
    if album_artists:
        meta.album_artist = album_artists[0]
    return meta


def search_songs(backend: YtmBackend, query: str, *, limit: int = 10, kind: str = "songs") -> list[TrackMeta]:
    rows = backend.search(query, "videos" if kind == "videos" else "songs", limit)
    out = []
    for row in rows or []:
        meta = parse_search_song(row) if isinstance(row, dict) else None
        if meta:
            if kind == "songs" and meta.source_kind == "other" and not row.get("videoType"):
                meta.source_kind = "topic"
            out.append(meta)
    return out


def track_details(backend: YtmBackend, video_id: str) -> tuple[TrackMeta | None, list[str]]:
    notes: list[str] = []
    meta: TrackMeta | None = None
    try:
        tracks = (backend.get_watch_playlist(video_id, 1) or {}).get("tracks") or []
        if tracks:
            meta = parse_watch_track(tracks[0])
    except YtmError as exc:
        notes.append(f"watch playlist: {exc}")
    song: TrackMeta | None = None
    try:
        song = parse_song(backend.get_song(video_id))
    except YtmError as exc:
        notes.append(f"song: {exc}")
    if meta is None:
        meta = song
        if meta is None:
            return None, notes
    elif song:
        meta.source_kind = song.source_kind
        meta.duration = meta.duration or song.duration
        meta.cover_url = meta.cover_url or song.cover_url
        meta.artists = meta.artists or song.artists
        meta.title = meta.title or song.title
    if meta.album_id:
        try:
            apply_album(meta, backend.get_album(meta.album_id))
        except YtmError as exc:
            notes.append(f"album: {exc}")
    else:
        notes.append("no album on this video (an upload or a music video)")
    return meta, notes
