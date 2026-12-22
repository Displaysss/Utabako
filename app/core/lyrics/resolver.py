from __future__ import annotations

import importlib.util
import logging
import re
import sys
import unicodedata
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher

from app.core.lyrics import lrc, romaji as romaji_mod
from app.core.lyrics.base import Candidate, Provider, ProviderError, TrackQuery
from app.core.lyrics.match import rank
from app.core.models import LyricLine, LyricsDoc

log = logging.getLogger(__name__)

MIN_COVERAGE = 0.6
MIN_LINE_SIMILARITY = 0.6
CACHE_TABLE = "lyrics_cache"
CACHE_VERSION = 5
GAP_SIMILARITY = 0.4
MAX_SPAN = 6
SOURCE_ORDER = ("vocawiki", "vocadb")

_ENGLISH = re.compile(r"\b(the|you|your|we|are|this|that|with|of|and|is|it|my|be|i'm|don't|can't|let's)\b", re.IGNORECASE)
ENGLISH_SHARE = 0.4
MAX_TRIES = 6
_ROMAJI_WORD = re.compile(r"(?:(?:sh|ch|ts|[kgnhbpmr]y|[kgsztdnhbpmyrwfj])?[aiueo]|n|([kstpgzdcb])(?=\1))+", re.IGNORECASE)
ROMAJI_SHARE = 0.25


def _is_romaji_line(line: str) -> bool:
    words = re.findall(r"[a-z]+", line.casefold())
    return len(words) >= 3 and all(_ROMAJI_WORD.fullmatch(w) for w in words)


def split_titles(titles: list[str]) -> list[str]:
    out: list[str] = []
    for title in titles:
        halves = [h.strip() for h in title.split(" - ")]
        if len(halves) == 2 and all(halves) and romaji_mod.has_japanese(halves[0]) != romaji_mod.has_japanese(halves[1]):
            japanese, other = sorted(halves, key=lambda h: not romaji_mod.has_japanese(h))
            out += [japanese, title, other]
        else:
            out.append(title)
    return list(dict.fromkeys(out))


def is_translation(doc: LyricsDoc, query: TrackQuery) -> bool:
    if not any(romaji_mod.has_japanese(t) for t in query.titles):
        return False
    lines = [l.text.replace("\u2019", "'") for l in doc.lines if l.text.strip()]
    if not lines or any(romaji_mod.has_japanese(t) for t in lines):
        return False
    if sum(map(_is_romaji_line, lines)) >= ROMAJI_SHARE * len(lines):
        return False
    return sum(1 for t in lines if _ENGLISH.search(t)) >= ENGLISH_SHARE * len(lines)


_DROP = re.compile(r"[\W_]+", re.UNICODE)


def line_key(text: str) -> str:
    return _DROP.sub("", unicodedata.normalize("NFKC", text or "").casefold())


@dataclass
class Resolution:
    doc: LyricsDoc | None
    query: TrackQuery
    steps: list[str] = field(default_factory=list)
    used: dict[str, str] = field(default_factory=dict)
    from_cache: bool = False

    @property
    def found(self) -> bool:
        return self.doc is not None and any(l.text for l in self.doc.lines)


def align_docs(base: LyricsDoc, other: LyricsDoc) -> tuple[dict[int, int], float]:
    b_idx = [i for i, l in enumerate(base.lines) if line_key(l.text)]
    o_idx = [j for j, l in enumerate(other.lines) if line_key(l.text)]
    b_keys = [line_key(base.lines[i].text) for i in b_idx]
    o_keys = [line_key(other.lines[j].text) for j in o_idx]
    pairs: dict[int, int] = {}
    if not b_keys or not o_keys:
        return pairs, 0.0
    sm = SequenceMatcher(None, b_keys, o_keys, autojunk=False)
    for tag, a0, a1, c0, c1 in sm.get_opcodes():
        if tag == "equal":
            for k in range(a1 - a0):
                pairs[b_idx[a0 + k]] = o_idx[c0 + k]
        elif tag == "replace":
            c = c0
            for a in range(a0, a1):
                for cc in range(c, c1):
                    if SequenceMatcher(None, b_keys[a], o_keys[cc]).ratio() >= MIN_LINE_SIMILARITY:
                        pairs[b_idx[a]] = o_idx[cc]
                        c = cc + 1
                        break
    return pairs, len(pairs) / len(b_keys)


def _fold(text: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "\u30a1" <= c <= "\u30f6" else c for c in line_key(text))


def align_spans(base: LyricsDoc, other: LyricsDoc) -> tuple[dict[int, list[int]], float]:
    b_idx = [i for i, l in enumerate(base.lines) if line_key(l.text)]
    o_idx = [j for j, l in enumerate(other.lines) if line_key(l.text)]
    a = [_fold(base.lines[i].text) for i in b_idx]
    b = [_fold(other.lines[j].text) for j in o_idx]
    n, m = len(a), len(b)
    if not n or not m:
        return {}, 0.0

    memo: dict[tuple[int, int, int], float] = {}

    def unmatched(i: int, j: int, k: int) -> float:
        key = (i, j, k)
        if key not in memo:
            joined = "".join(b[j:j + k])
            la, lc = len(a[i]), len(joined)
            memo[key] = (la + lc) * (1 - SequenceMatcher(None, a[i], joined, autojunk=False).ratio()) + 0.01 * (k - 1)
        return memo[key]

    INF = float("inf")
    f = [[INF] * (m + 1) for _ in range(n + 1)]
    back: list[list[tuple[str, int] | None]] = [[None] * (m + 1) for _ in range(n + 1)]
    f[0][0] = 0.0
    for i in range(n + 1):
        for j in range(m + 1):
            cur = f[i][j]
            if cur == INF:
                continue
            if i < n and cur + len(a[i]) < f[i + 1][j]:
                f[i + 1][j], back[i + 1][j] = cur + len(a[i]), ("skip_a", 1)
            if j < m and cur + len(b[j]) < f[i][j + 1]:
                f[i][j + 1], back[i][j + 1] = cur + len(b[j]), ("skip_b", 1)
            if i < n:
                for k in range(1, min(MAX_SPAN, m - j) + 1):
                    c = cur + unmatched(i, j, k)
                    if c < f[i + 1][j + k]:
                        f[i + 1][j + k], back[i + 1][j + k] = c, ("match", k)
    chosen: dict[int, tuple[int, int]] = {}
    i, j = n, m
    while i > 0 or j > 0:
        kind, k = back[i][j]
        if kind == "skip_a":
            i -= 1
        elif kind == "skip_b":
            j -= 1
        else:
            i -= 1
            j -= k
            chosen[i] = (j, k)

    def both_ways(i: int, j: int, k: int) -> float:
        joined = "".join(b[j:j + k])
        la, lc = len(a[i]), len(joined)
        matched = SequenceMatcher(None, a[i], joined, autojunk=False).ratio() * (la + lc) / 2
        return min(matched / la, matched / lc) if la and lc else 0.0

    accepted = {i: (j, k) for i, (j, k) in chosen.items() if both_ways(i, j, k) >= MIN_LINE_SIMILARITY}
    for i in range(n):
        if i in accepted:
            continue
        prev = next((x for x in range(i - 1, -1, -1) if x in accepted), None)
        nxt = next((x for x in range(i + 1, n) if x in accepted), None)
        if (prev is None and i != 0) or (prev is not None and prev != i - 1):
            continue
        if (nxt is None and i != n - 1) or (nxt is not None and nxt != i + 1):
            continue
        lo = accepted[prev][0] + accepted[prev][1] if prev is not None else 0
        hi = accepted[nxt][0] if nxt is not None else m
        gap = hi - lo
        if 1 <= gap <= MAX_SPAN and both_ways(i, lo, gap) >= GAP_SIMILARITY:
            accepted[i] = (lo, gap)
    spans = {b_idx[i]: [o_idx[x] for x in range(j, j + k)] for i, (j, k) in accepted.items()}
    return spans, len(spans) / n


def _piece(line: LyricLine, layer: str) -> str | None:
    value = line.romaji if layer == "romaji" else line.translation
    if value:
        return value
    if line.text and not romaji_mod.has_japanese(line.text) and not re.search(r"[\uac00-\ud7a3\u3131-\u318e]", line.text):
        return line.text.strip()
    return None


def _join(rows: list[LyricLine], layer: str) -> str | None:
    pieces = [_piece(r, layer) for r in rows]
    if not pieces or any(p is None for p in pieces):
        return None
    return (" " if layer == "romaji" else " / ").join(pieces)


def merge_layers(base: LyricsDoc, other: LyricsDoc, min_coverage: float = MIN_COVERAGE):
    spans, coverage = align_spans(base, other)
    if coverage < min_coverage:
        return base, 0, 0, coverage
    lines, n_rom, n_tr = [], 0, 0
    for i, line in enumerate(base.lines):
        rows = [other.lines[j] for j in spans.get(i, [])]
        if not rows:
            lines.append(line)
            continue
        rom, tr = line.romaji, line.translation
        if not rom:
            got = _join(rows, "romaji")
            if got and got.casefold() != (line.text or "").strip().casefold():
                rom, n_rom = got, n_rom + 1
        if not tr:
            got = _join(rows, "translation")
            if got and got.casefold() != (line.text or "").strip().casefold():
                tr, n_tr = got, n_tr + 1
        lines.append(replace(line, romaji=rom, translation=tr))
    return replace(base, lines=lines), n_rom, n_tr, coverage


class Resolver:
    def __init__(self, providers: list[Provider], reader=None, cache=None, cache_ttl: float | None = 7 * 86400) -> None:
        self.providers = sorted((p for p in providers if p.enabled), key=lambda p: (p.priority, p.name))
        self.reader = reader
        self.cache, self.cache_ttl = cache, cache_ttl

    def _cache_key(self, query: TrackQuery) -> str:
        names = ",".join(sorted(p.name for p in self.providers))
        return f"resolved:{CACHE_VERSION}:{query.key}:{int(query.duration or 0)}:{names}"

    def _best(self, provider: Provider, query: TrackQuery, steps: list[str], candidates=None,
              english_song: bool = False) -> LyricsDoc | None:
        try:
            found = provider.search(query) if candidates is None else candidates
            ranked = rank(query, found, priorities={provider.name: provider.priority})
            if not ranked:
                note = getattr(provider, "last_note", "")
                steps.append(f"{provider.name}: nothing matched" + (f" ({note})" if note else ""))
                return None
            failed = 0
            for m in ranked[:MAX_TRIES]:
                if failed >= 2:
                    break
                try:
                    doc = provider.fetch(m.candidate)
                except ProviderError as exc:
                    failed += 1
                    steps.append(f"{provider.name}: {m.candidate.title} could not be downloaded ({exc})")
                    continue
                if not english_song and is_translation(doc, query):
                    steps.append(f"{provider.name}: {m.candidate.title} is an English translation of a Japanese song; skipped")
                    continue
                before = len(doc.lines)
                doc = lrc.strip_sections(doc)
                removed = before - len(doc.lines)
                kind = "synced" if doc.synced else "plain"
                extra = []
                if doc.has_romaji:
                    extra.append("romaji")
                if doc.has_translation:
                    extra.append("translation")
                steps.append(
                    f"{provider.name}: {m.candidate.title} / {m.candidate.artist or '?'} score {m.score:.2f}, "
                    f"{len(doc.lines)} lines, {kind}" + (", " + "+".join(extra) if extra else "")
                    + (f", {removed} section label(s) removed" if removed else "")
                )
                return replace(doc, source=doc.source or provider.name)
        except ProviderError as exc:
            steps.append(f"{provider.name}: failed ({exc})")
            log.warning("provider %s failed: %s", provider.name, exc)
        return None

    def resolve(self, query: TrackQuery, use_cache: bool = True) -> Resolution:
        from app.core.lyrics.providers.vocadb import enrich_query

        query = replace(query, titles=split_titles(query.titles))
        key = self._cache_key(query)
        if use_cache and self.cache is not None:
            hit = self.cache.get(CACHE_TABLE, key)
            if isinstance(hit, dict) and hit.get("doc"):
                doc = LyricsDoc.from_dict(hit["doc"])
                return Resolution(doc, query, ["answered from the lyrics cache"], dict(hit.get("used") or {}), True)

        steps: list[str] = []
        original_query = query

        vocadb_candidates = None
        english_song = False
        enricher = next((p for p in self.providers if hasattr(p, "find_songs")), None)
        if enricher is not None:
            try:
                songs = enricher.find_songs(query)
                vocadb_candidates = songs
                ranked = rank(query, songs)
                if ranked:
                    best = ranked[0].candidate
                    query = enrich_query(query, best)
                    english_song = str(best.extra.get("language") or "").startswith("en")
                    steps.append(
                        f"{enricher.name}: identified {best.title} / {best.artist} [{best.id}]; "
                        f"{len(query.titles) - len(original_query.titles)} more title(s), "
                        f"{len(query.artists) - len(original_query.artists)} more artist name(s) added to the search"
                    )
                else:
                    steps.append(f"{enricher.name}: song not identified (searching with the original query)")
            except ProviderError as exc:
                steps.append(f"{enricher.name}: failed ({exc})")
                vocadb_candidates = None

        docs: list[tuple[str, LyricsDoc]] = []
        for p in self.providers:
            if not p.supports(query):
                continue
            if p is enricher and vocadb_candidates is not None:
                cands = [c for c in vocadb_candidates if c.extra.get("lyrics")]
                doc = self._best(p, query, steps, candidates=cands, english_song=english_song)
            else:
                doc = self._best(p, query, steps, english_song=english_song)
            if doc is not None and any(l.text for l in doc.lines):
                docs.append((p.name, doc))

        if not docs:
            steps.append("no provider had lyrics for this song")
            return Resolution(None, query, steps)

        used: dict[str, str] = {}
        synced = [(n, d) for n, d in docs if d.synced]
        if synced:
            base_name, base = synced[0]
            used["timing"] = base_name
            rest = [(n, d) for n, d in docs if n != base_name]
        else:
            ordered = sorted(docs, key=lambda nd: -(int(nd[1].has_romaji) + int(nd[1].has_translation)))
            base_name, base = ordered[0]
            rest = [(n, d) for n, d in docs if n != base_name]
            steps.append("no synced lyrics found: result has no timestamps")
        used["text"] = base_name
        if base.has_romaji:
            used["romaji"] = base_name
        if base.has_translation:
            used["translation"] = base_name
        order = {n: r for r, n in enumerate(SOURCE_ORDER)}
        rest.sort(key=lambda nd: (order.get(nd[0], len(order)), -int(nd[1].has_romaji) - int(nd[1].has_translation), nd[0]))
        coverages = []
        for name, other in rest:
            if not (other.has_romaji or other.has_translation):
                continue
            base, n_rom, n_tr, cov = merge_layers(base, other)
            coverages.append(cov)
            if cov < MIN_COVERAGE:
                steps.append(f"{name}: text differs from {base_name} (only {cov:.0%} of lines match); not merged")
                continue
            steps.append(f"{name}: matched {cov:.0%} of lines; added romaji to {n_rom} and translation to {n_tr} lines")
            if n_rom:
                used.setdefault("romaji", name)
            if n_tr:
                used.setdefault("translation", name)

        missing = [l for l in base.lines if l.text and romaji_mod.has_japanese(l.text) and not l.romaji]
        if missing:
            if self.reader is None:
                steps.append(f"romaji: {len(missing)} Japanese line(s) have none and pykakasi is not available")
            else:
                try:
                    base, n = romaji_mod.fill_romaji(base, self.reader)
                finally:
                    getattr(self.reader, "close", lambda: None)()
                if n:
                    steps.append(f"romaji: pykakasi added {n} line(s)")
                    used["romaji"] = used["romaji"] + "+pykakasi" if "romaji" in used else "pykakasi"

        names = [used.get("timing") or used["text"]] + [
            n for n in dict.fromkeys(v.split("+")[0] for k, v in used.items() if k in ("romaji", "translation"))
        ]
        tags = dict(base.tags)
        tags.setdefault("ti", original_query.title)
        if original_query.artist:
            tags.setdefault("ar", original_query.artist)
        doc = replace(
            base,
            source="+".join(dict.fromkeys(names)),
            tags=tags,
            confidence=min(coverages) if coverages else base.confidence,
        )
        res = Resolution(doc, query, steps, used)
        if self.cache is not None and use_cache:
            self.cache.put(CACHE_TABLE, key, {"doc": doc.to_dict(), "used": used}, self.cache_ttl)
        return res


def default_providers(client, ttl: float | None = None) -> list[Provider]:
    from app.core.lyrics.providers.lrclib import LrclibProvider
    from app.core.lyrics.providers.vocadb import VocaDbProvider
    from app.core.lyrics.providers.vocawiki import VocaWikiProvider

    return [VocaWikiProvider(client, ttl=ttl), VocaDbProvider(client, ttl=ttl), LrclibProvider(client, ttl=ttl)]


def default_reader():
    if importlib.util.find_spec("pykakasi") is None:
        return None
    from app.core.lyrics.romaji_process import ProcessReader

    return ProcessReader()
