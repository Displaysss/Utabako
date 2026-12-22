from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field, fields
from enum import Enum
from typing import Any, Literal

SourceKind = Literal["topic", "mv", "other"]


@dataclass
class TrackMeta:
    title: str
    artists: list[str] = field(default_factory=list)
    album_artist: str | None = None
    album: str | None = None
    track_no: int | None = None
    track_total: int | None = None
    year: int | None = None
    duration: float | None = None
    video_id: str | None = None
    source_kind: str = "other"
    cover_url: str | None = None
    artist_image_url: str | None = None
    vocadb_id: int | None = None
    mbid: str | None = None
    album_id: str | None = None
    album_type: str | None = None
    producers: list[str] = field(default_factory=list)
    vocalists: list[str] = field(default_factory=list)

    @property
    def artist_line(self) -> str:
        return ", ".join(self.artists)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "TrackMeta":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})


@dataclass
class LyricLine:
    t: float | None
    text: str
    romaji: str | None = None
    translation: str | None = None


@dataclass
class LyricsDoc:
    lines: list[LyricLine] = field(default_factory=list)
    synced: bool = False
    source: str = ""
    confidence: float | None = None
    language: str | None = None
    tags: dict = field(default_factory=dict)

    @property
    def has_romaji(self) -> bool:
        return any(l.romaji for l in self.lines)

    @property
    def has_translation(self) -> bool:
        return any(l.translation for l in self.lines)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "LyricsDoc":
        lines = [LyricLine(**l) for l in data.get("lines", [])]
        return cls(
            lines=lines,
            synced=bool(data.get("synced", False)),
            source=data.get("source", ""),
            confidence=data.get("confidence"),
            language=data.get("language"),
            tags=dict(data.get("tags", {})),
        )


class JobState(str, Enum):
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    TAGGING = "tagging"
    LYRICS = "lyrics"
    SYNCING = "syncing"
    EMBEDDING = "embedding"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def finished(self) -> bool:
        return self in (JobState.DONE, JobState.FAILED, JobState.CANCELLED)


@dataclass
class Job:
    input: str
    id: int | None = None
    state: JobState = JobState.QUEUED
    meta: TrackMeta | None = None
    error: str | None = None
    created_at: float = 0.0
    updated_at: float = 0.0
    attempts: int = 0
    not_before: float = 0.0
    options: dict = field(default_factory=dict)
    result: dict = field(default_factory=dict)
    error_kind: str | None = None


_BRACKETS = re.compile(r"[\[\(\{【（［｛「『<＜].*?[\]\)\}】）］｝」』>＞]")
_NON_WORD = re.compile(r"[^\w]+", re.UNICODE)


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold()
    text = _BRACKETS.sub(" ", text)
    return _NON_WORD.sub(" ", text).strip()


def track_key(artist: str, title: str) -> str:
    return f"{normalize_text(artist)}|{normalize_text(title)}"
