from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field, fields

from app.core.models import LyricsDoc, TrackMeta, track_key


class ProviderError(Exception):
    pass


def _dedupe(items) -> list[str]:
    seen, out = set(), []
    for x in items:
        x = (x or "").strip()
        if x and x.casefold() not in seen:
            seen.add(x.casefold())
            out.append(x)
    return out


@dataclass
class TrackQuery:

    titles: list[str]
    artists: list[str] = field(default_factory=list)
    album: str | None = None
    duration: float | None = None

    @property
    def title(self) -> str:
        return self.titles[0] if self.titles else ""

    @property
    def artist(self) -> str:
        return self.artists[0] if self.artists else ""

    @property
    def key(self) -> str:
        return track_key(self.artist, self.title)

    @classmethod
    def simple(cls, artist: str, title: str, duration: float | None = None) -> "TrackQuery":
        return cls(titles=[title], artists=[artist] if artist else [], duration=duration)

    @classmethod
    def from_meta(cls, meta: TrackMeta, title_aliases=(), artist_aliases=()) -> "TrackQuery":
        return cls(
            titles=_dedupe([meta.title, *title_aliases]),
            artists=_dedupe([*meta.producers, *meta.artists, *artist_aliases, *meta.vocalists]),
            album=meta.album,
            duration=meta.duration,
        )


@dataclass
class Candidate:

    provider: str
    id: str
    title: str
    artist: str = ""
    album: str | None = None
    duration: float | None = None
    synced: bool = False
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Candidate":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})


class Provider(ABC):
    name: str = ""
    priority: int = 100
    capabilities: frozenset[str] = frozenset()
    enabled: bool = True

    @abstractmethod
    def search(self, query: TrackQuery) -> list[Candidate]:
        pass

    @abstractmethod
    def fetch(self, candidate: Candidate) -> LyricsDoc:
        pass

    def supports(self, query: TrackQuery) -> bool:
        return True


class ProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, Provider] = {}

    def register(self, provider: Provider) -> Provider:
        if not provider.name:
            raise ValueError("provider needs a name")
        if provider.name in self._providers:
            raise ValueError(f"provider already registered: {provider.name}")
        self._providers[provider.name] = provider
        return provider

    def unregister(self, name: str) -> None:
        del self._providers[name]

    def get(self, name: str) -> Provider:
        return self._providers[name]

    def names(self) -> list[str]:
        return [p.name for p in self.all()]

    def all(self) -> list[Provider]:
        return sorted(self._providers.values(), key=lambda p: (p.priority, p.name))

    def active(self, query: TrackQuery | None = None) -> list[Provider]:
        return [p for p in self.all() if p.enabled and (query is None or p.supports(query))]
