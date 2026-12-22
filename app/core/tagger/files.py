from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from app.core.tagger.common import TagBundle, TagError


@dataclass(frozen=True)
class Handler:
    name: str
    read: Callable[[str], TagBundle]
    write: Callable[[str, TagBundle], None]
    synced_lyrics: bool
    artist_picture: bool


SUPPORTED = (".mp3", ".m4a", ".mp4", ".flac")


def handler_for(path: str) -> Handler:
    ext = "." + path.rsplit(".", 1)[-1].lower() if "." in path else ""
    if ext == ".mp3":
        from app.core.tagger import mp3

        return Handler("MP3", mp3.read_mp3, mp3.write_mp3, True, True)
    if ext in (".m4a", ".mp4"):
        from app.core.tagger import m4a

        return Handler("M4A", m4a.read_m4a, m4a.write_m4a, m4a.SUPPORTS_SYLT, m4a.SUPPORTS_ARTIST_PICTURE)
    if ext == ".flac":
        from app.core.tagger import flac

        return Handler("FLAC", flac.read_flac, flac.write_flac, flac.SUPPORTS_SYLT, flac.SUPPORTS_ARTIST_PICTURE)
    raise TagError(f"{ext or 'this'} files are not supported (use {', '.join(SUPPORTED)})")
