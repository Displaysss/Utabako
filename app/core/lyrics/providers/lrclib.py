from __future__ import annotations

import logging

from app.core.http import HttpClient, HttpError
from app.core.lyrics.base import Candidate, Provider, ProviderError, TrackQuery
from app.core.lyrics.lrc import parse_lrc
from app.core.lyrics.match import score_candidate, split_credit
from app.core.lyrics.textutil import noaccent, search_title
from app.core.models import LyricsDoc

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://lrclib.net"


def _unique(items, limit: int) -> list[str]:
    seen, out = set(), []
    for x in items:
        x = (x or "").strip()
        if x and x.casefold() not in seen:
            seen.add(x.casefold())
            out.append(x)
    return out[:limit]


def has_lyrics(item: dict) -> bool:
    return bool(item.get("plainLyrics") or item.get("syncedLyrics"))


def candidate_from_item(item: dict, provider: str = "lrclib") -> Candidate:
    return Candidate(
        provider=provider,
        id=str(item.get("id", "")),
        title=item.get("trackName") or item.get("name") or "",
        artist=item.get("artistName") or "",
        album=item.get("albumName") or None,
        duration=float(item["duration"]) if item.get("duration") is not None else None,
        synced=bool(item.get("syncedLyrics")),
        extra={
            "plain": item.get("plainLyrics") or "",
            "synced": item.get("syncedLyrics") or "",
            "instrumental": bool(item.get("instrumental")),
            "word_sync": bool(item.get("hasWordSync")),
        },
    )


def item_to_doc(item: dict, source: str = "lrclib") -> LyricsDoc:
    synced = item.get("syncedLyrics") or ""
    if synced.strip():
        doc = parse_lrc(synced, source=source)
        if doc.synced and doc.lines:
            return doc
    plain = item.get("plainLyrics") or ""
    if plain.strip():
        return parse_lrc(plain, source=source)
    if synced.strip():
        return parse_lrc(synced, source=source)
    raise ProviderError(f"{source}: entry has no lyrics")


class LrclibProvider(Provider):
    name = "lrclib"
    priority = 20
    capabilities = frozenset({"synced", "plain"})

    def __init__(
        self,
        http: HttpClient,
        base_url: str = DEFAULT_BASE_URL,
        ttl: float | None = None,
        max_get: int = 6,
        max_searches: int = 6,
        max_results: int = 10,
    ) -> None:
        self.http, self.base_url, self.ttl = http, base_url.rstrip("/"), ttl
        self.max_get, self.max_searches, self.max_results = max_get, max_searches, max_results

    def _get(self, path: str, **params):
        try:
            return self.http.get_json(self.base_url + path, params=params or None, ttl=self.ttl, none_on_404=True)
        except HttpError as exc:
            raise ProviderError(f"{self.name}: {exc}") from exc

    @staticmethod
    def _title_variants(query: TrackQuery) -> list[str]:
        out = []
        for t in query.titles:
            st = search_title(t)
            out += [t, st, noaccent(st)]
        return _unique(out, 4)

    @staticmethod
    def _artist_variants(query: TrackQuery) -> list[str]:
        out = []
        for credit in query.artists:
            parts = split_credit(credit)
            out += [credit, parts[0] if parts else ""]
        return _unique(out, 4)

    def _exact(self, query: TrackQuery) -> dict | None:
        if query.duration is None:
            return None
        tries = 0
        for artist in self._artist_variants(query):
            for title in self._title_variants(query):
                if tries >= self.max_get:
                    return None
                tries += 1
                hit = self._get("/api/get", track_name=title, artist_name=artist, duration=int(round(query.duration)))
                if isinstance(hit, dict) and has_lyrics(hit):
                    return hit
        return None

    def _search_queries(self, query: TrackQuery) -> list[str]:
        artists = [split_credit(a)[0] if split_credit(a) else a for a in query.artists][:2]
        out = []
        for t in query.titles:
            st = search_title(t)
            out += [f"{st} {a}" for a in artists] + [f"{noaccent(st)} {a}" for a in artists[:1]] + [st, noaccent(st)]
        return _unique(out, self.max_searches)

    def search(self, query: TrackQuery) -> list[Candidate]:
        exact = self._exact(query)
        if exact is not None:
            return [candidate_from_item(exact, self.name)]
        out: list[Candidate] = []
        seen: set[str] = set()
        for q in self._search_queries(query):
            results = self._get("/api/search", q=q)
            items = [r for r in (results if isinstance(results, list) else []) if isinstance(r, dict) and has_lyrics(r)]
            fresh = []
            for item in items:
                cand = candidate_from_item(item, self.name)
                if cand.id not in seen:
                    seen.add(cand.id)
                    fresh.append(cand)
            out += fresh
            if any(score_candidate(query, c).accepted for c in fresh):
                break
        return out[: self.max_results]

    def fetch(self, candidate: Candidate) -> LyricsDoc:
        extra = candidate.extra or {}
        if extra.get("plain") or extra.get("synced"):
            return item_to_doc({"plainLyrics": extra.get("plain"), "syncedLyrics": extra.get("synced")}, self.name)
        item = self._get(f"/api/get/{candidate.id}")
        if not isinstance(item, dict) or not has_lyrics(item):
            raise ProviderError(f"{self.name}: no lyrics for entry {candidate.id}")
        return item_to_doc(item, self.name)
