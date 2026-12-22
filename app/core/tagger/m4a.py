from __future__ import annotations

from pathlib import Path

from app.core.tagger.common import Picture, TagBundle, TagError

SUPPORTS_SYLT = False
SUPPORTS_ARTIST_PICTURE = False

NAME, ARTIST, ALBUM_ARTIST, ALBUM = "\xa9nam", "\xa9ART", "aART", "\xa9alb"
TRACK, YEAR, COVER, LYRICS = "trkn", "\xa9day", "covr", "\xa9lyr"


def _mutagen():
    try:
        from mutagen import mp4
    except ImportError as exc:
        raise TagError("mutagen is not installed (pip install mutagen)") from exc
    return mp4


def _open(mp4, path: Path):
    if not path.is_file():
        raise TagError(f"file not found: {path}")
    try:
        return mp4.MP4(str(path))
    except Exception as exc:
        raise TagError(f"cannot read {path} as M4A: {exc}") from exc


def _first(tags, key: str):
    values = tags.get(key)
    return str(values[0]) if values else None


def write_m4a(path: str | Path, bundle: TagBundle) -> None:
    mp4 = _mutagen()
    path = Path(path)
    f = _open(mp4, path)
    if f.tags is None:
        f.add_tags()
    tags = f.tags

    def drop(key: str) -> None:
        if key in tags:
            del tags[key]

    def set_text(key: str, value) -> None:
        if value is None:
            return
        drop(key)
        if value != "":
            tags[key] = [value]

    set_text(NAME, bundle.title)
    set_text(ARTIST, bundle.artist)
    set_text(ALBUM_ARTIST, bundle.album_artist)
    set_text(ALBUM, bundle.album)
    if bundle.track_no is not None:
        drop(TRACK)
        if bundle.track_no > 0:
            tags[TRACK] = [(bundle.track_no, bundle.track_total or 0)]
    if bundle.year is not None:
        drop(YEAR)
        if bundle.year > 0:
            tags[YEAR] = [str(bundle.year)]
    if bundle.cover is not None:
        drop(COVER)
        if bundle.cover.data:
            fmt = mp4.MP4Cover.FORMAT_PNG if bundle.cover.mime == "image/png" else mp4.MP4Cover.FORMAT_JPEG
            tags[COVER] = [mp4.MP4Cover(bundle.cover.data, imageformat=fmt)]
    set_text(LYRICS, bundle.lyrics)
    try:
        f.save()
    except Exception as exc:
        raise TagError(f"cannot write tags to {path}: {exc}") from exc


def read_m4a(path: str | Path) -> TagBundle:
    mp4 = _mutagen()
    path = Path(path)
    f = _open(mp4, path)
    out = TagBundle()
    info = getattr(f, "info", None)
    length = getattr(info, "length", None)
    out.duration = float(length) if length else None
    codec = getattr(info, "codec", "") or ""
    out.container = f"MP4 ({codec})" if codec else "MP4"
    tags = f.tags
    if not tags:
        return out
    out.title, out.artist = _first(tags, NAME), _first(tags, ARTIST)
    out.album_artist, out.album = _first(tags, ALBUM_ARTIST), _first(tags, ALBUM)
    trkn = tags.get(TRACK)
    if trkn:
        no, total = trkn[0]
        out.track_no, out.track_total = (int(no) or None), (int(total) or None)
    year = _first(tags, YEAR)
    if year and year[:4].isdigit():
        out.year = int(year[:4])
    covers = tags.get(COVER)
    if covers:
        data = bytes(covers[0])
        mime = "image/png" if getattr(covers[0], "imageformat", None) == mp4.MP4Cover.FORMAT_PNG else Picture.sniff(data)
        out.cover = Picture(data, mime)
    out.lyrics = _first(tags, LYRICS)
    return out
