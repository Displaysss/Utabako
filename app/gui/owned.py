from __future__ import annotations

import os
import re

from app.core import library
from app.core.models import JobState, normalize_text

_ARTISTS = re.compile(r"\s*(?:,|;|/|&|、|×|\bfeat\.?|\bft\.)\s*", re.IGNORECASE)


def _plain(text: str) -> str:
    return normalize_text(text) or (text or "").casefold().strip()


def _names(artist: str) -> set[str]:
    return {_plain(part) for part in _ARTISTS.split(artist or "") if part.strip()}


class Owned:
    def __init__(self) -> None:
        self.ids: dict[str, str] = {}
        self.titles: dict[str, list[tuple[set[str], str]]] = {}

    def add(self, video_id: str | None, title: str | None, artist: str | None, path: str) -> None:
        if video_id:
            self.ids[video_id] = path
        if title and artist:
            self.titles.setdefault(_plain(title), []).append((_names(artist), path))

    def find(self, video_id: str, title: str, artist: str) -> str | None:
        if video_id in self.ids:
            return self.ids[video_id]
        names = _names(artist)
        return next((path for have, path in self.titles.get(_plain(title), []) if have & names), None)


def load(service) -> Owned:
    owned = Owned()
    tracks = {os.path.normcase(r["path"]): r for r in library.rows(service.cache) if os.path.isfile(r["path"])}
    for row in tracks.values():
        owned.add(row["video_id"], row["title"], row["artist"], row["path"])
    for job in service.queue.list([JobState.DONE]):
        path = job.result.get("path") or ""
        if path and os.path.isfile(path):
            row = tracks.get(os.path.normcase(path)) or {}
            owned.add(job.result.get("video_id"), row.get("title"), row.get("artist"), path)
    return owned


def history(service) -> list[dict]:
    tracks = {os.path.normcase(r["path"]): r for r in library.rows(service.cache)}
    out = []
    for job in service.queue.list([JobState.DONE], limit=500, newest_first=True):
        video_id = job.result.get("video_id")
        if video_id:
            row = tracks.get(os.path.normcase(job.result.get("path") or "")) or {}
            out.append({"video_id": video_id, "title": row.get("title") or "", "artist": row.get("artist") or ""})
    return out
