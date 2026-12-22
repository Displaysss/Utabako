from __future__ import annotations

import struct
from pathlib import Path

from app.core.tagger.common import Picture, TagBundle, TagError

SUPPORTS_SYLT = False
SUPPORTS_ARTIST_PICTURE = True

COVER_FRONT = 3
COVER_ARTIST = 8


def _mutagen():
    try:
        from mutagen import flac
    except ImportError as exc:
        raise TagError("mutagen is not installed (pip install mutagen)") from exc
    return flac


def _open(flac, path: Path):
    if not path.is_file():
        raise TagError(f"file not found: {path}")
    try:
        return flac.FLAC(str(path))
    except Exception as exc:
        raise TagError(f"cannot read {path} as FLAC: {exc}") from exc


def image_size(data: bytes) -> tuple[int, int]:
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", data[16:24])
        if data[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                length = struct.unpack(">H", data[i + 2:i + 4])[0]
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return w, h
                i += 2 + length
    except (struct.error, IndexError):
        pass
    return 0, 0


def _first(tags, *keys: str):
    for key in keys:
        values = tags.get(key)
        if values:
            return str(values[0])
    return None


def write_flac(path: str | Path, bundle: TagBundle) -> None:
    flac = _mutagen()
    path = Path(path)
    f = _open(flac, path)
    if f.tags is None:
        f.add_tags()
    tags = f.tags

    def drop(*keys: str) -> None:
        for key in keys:
            if key in tags:
                del tags[key]

    def set_text(key: str, value, *also_drop: str) -> None:
        if value is None:
            return
        drop(key, *also_drop)
        if value != "":
            tags[key] = [value]

    set_text("TITLE", bundle.title)
    set_text("ARTIST", bundle.artist)
    set_text("ALBUMARTIST", bundle.album_artist)
    set_text("ALBUM", bundle.album)
    if bundle.track_no is not None:
        drop("TRACKNUMBER", "TRACKTOTAL", "TOTALTRACKS")
        if bundle.track_no > 0:
            tags["TRACKNUMBER"] = [str(bundle.track_no)]
            if bundle.track_total:
                tags["TRACKTOTAL"] = [str(bundle.track_total)]
    if bundle.year is not None:
        drop("DATE", "YEAR")
        if bundle.year > 0:
            tags["DATE"] = [str(bundle.year)]
    set_text("LYRICS", bundle.lyrics, "UNSYNCEDLYRICS")

    for kind, pic, desc in ((COVER_FRONT, bundle.cover, "Cover"), (COVER_ARTIST, bundle.artist_picture, "Artist")):
        if pic is None:
            continue
        keep = [p for p in f.pictures if p.type != kind]
        f.clear_pictures()
        for p in keep:
            f.add_picture(p)
        if pic.data:
            block = flac.Picture()
            block.type, block.mime, block.desc, block.data = kind, pic.mime, desc, pic.data
            block.width, block.height = image_size(pic.data)
            block.depth = 24
            f.add_picture(block)
    try:
        f.save()
    except Exception as exc:
        raise TagError(f"cannot write tags to {path}: {exc}") from exc


def read_flac(path: str | Path) -> TagBundle:
    flac = _mutagen()
    path = Path(path)
    f = _open(flac, path)
    out = TagBundle()
    length = getattr(getattr(f, "info", None), "length", None)
    out.duration = float(length) if length else None
    out.container = "FLAC"
    for kind, attr in ((COVER_FRONT, "cover"), (COVER_ARTIST, "artist_picture")):
        found = [p for p in f.pictures if p.type == kind]
        if found:
            setattr(out, attr, Picture(bytes(found[0].data), found[0].mime or Picture.sniff(bytes(found[0].data))))
    tags = f.tags
    if not tags:
        return out
    out.title, out.artist = _first(tags, "TITLE"), _first(tags, "ARTIST")
    out.album_artist, out.album = _first(tags, "ALBUMARTIST"), _first(tags, "ALBUM")
    no = _first(tags, "TRACKNUMBER")
    if no:
        n, _, total = no.partition("/")
        out.track_no = int(n) if n.strip().isdigit() else None
        total = total or _first(tags, "TRACKTOTAL", "TOTALTRACKS") or ""
        out.track_total = int(total) if total.strip().isdigit() else None
    year = _first(tags, "DATE", "YEAR")
    if year and year[:4].isdigit():
        out.year = int(year[:4])
    out.lyrics = _first(tags, "LYRICS", "UNSYNCEDLYRICS")
    return out
