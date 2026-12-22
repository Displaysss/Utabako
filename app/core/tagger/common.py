from __future__ import annotations

from dataclasses import dataclass, field

EMBED_FORMATS = ("compatible", "standard", "plain")


class TagError(Exception):
    pass


@dataclass
class Picture:
    data: bytes
    mime: str = "image/jpeg"

    @staticmethod
    def sniff(data: bytes) -> str:
        return "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"

    @classmethod
    def from_bytes(cls, data: bytes) -> "Picture":
        return cls(data, cls.sniff(data))


@dataclass
class TagBundle:

    title: str | None = None
    artist: str | None = None
    album_artist: str | None = None
    album: str | None = None
    track_no: int | None = None
    track_total: int | None = None
    year: int | None = None
    cover: Picture | None = None
    artist_picture: Picture | None = None
    lyrics: str | None = None
    lyrics_lang: str = "und"
    synced: list[tuple[str, int]] | None = None
    duration: float | None = None
    container: str = ""

    @property
    def lyrics_state(self) -> str:
        if self.synced:
            return "synced"
        if self.lyrics:
            import re

            return "lrc" if re.search(r"^\s*\[\d{1,3}:\d{2}", self.lyrics, re.M) else "plain"
        return "none"


def primary_artist(credit: str | None) -> str | None:
    from app.core.lyrics.match import split_credit

    parts = split_credit(credit or "")
    return parts[0] if parts else None
