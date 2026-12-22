from __future__ import annotations


def apply(meta, edits: dict | None) -> None:
    e = edits or {}
    if e.get("title"):
        meta.title = e["title"]
    if e.get("artists"):
        meta.artists = list(e["artists"])
        meta.album_artist = None
    if e.get("year"):
        meta.year = int(e["year"])
    if e.get("album") and e["album"] != meta.album:
        meta.album = e["album"]
        meta.track_no = meta.track_total = meta.album_id = meta.album_type = None
    for key in ("track_no", "track_total"):
        if e.get(key):
            setattr(meta, key, int(e[key]))
