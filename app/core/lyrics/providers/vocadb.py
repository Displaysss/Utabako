from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from app.core.http import HttpClient, HttpError
from app.core.lyrics.base import Candidate, Provider, ProviderError, TrackQuery
from app.core.lyrics.match import rank, score_candidate
from app.core.lyrics.textutil import noaccent, search_title
from app.core.models import LyricLine, LyricsDoc

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://vocadb.net"
FIELDS = "Names,Artists,Albums,Lyrics"
CJK = re.compile(r"[぀-ヿ一-鿿]")
_LANG_CODES = {"japanese": "ja", "english": "en", "korean": "ko", "chinese": "zh", "romaji": "ja"}


def _unique(items, limit: int | None = None) -> list[str]:
    seen, out = set(), []
    for x in items:
        x = (x or "").strip()
        if x and x.casefold() not in seen:
            seen.add(x.casefold())
            out.append(x)
    return out if limit is None else out[:limit]


def _split_names(text: str | None) -> list[str]:
    return [p.strip() for p in (text or "").split(",") if p.strip()]


def lyric_entries(item: dict) -> list[dict]:
    return [e for e in (item.get("lyrics") or []) if isinstance(e, dict) and (e.get("value") or "").strip()]


def _kind(entry: dict) -> str:
    return str(entry.get("translationType") or "").strip().lower()


def has_lyrics(item: dict) -> bool:
    return any(_kind(e) == "original" for e in lyric_entries(item))


def _codes(entry: dict) -> list[str]:
    codes = [str(c).lower() for c in (entry.get("cultureCodes") or []) if c]
    if not codes and entry.get("language"):
        codes = [_LANG_CODES.get(str(entry["language"]).lower(), str(entry["language"]).lower())]
    return codes


def all_names(item: dict) -> list[str]:
    names = [item.get("defaultName"), item.get("name")]
    names += [n.get("value") for n in (item.get("names") or []) if isinstance(n, dict)]
    names += _split_names(item.get("additionalNames"))
    return _unique(names)


def _display_title(item: dict) -> str:
    default = (item.get("defaultName") or item.get("name") or "").strip()
    named = {}
    for n in item.get("names") or []:
        if isinstance(n, dict) and n.get("value"):
            named.setdefault(str(n.get("language", "")).lower(), n["value"].strip())
    for key in ("romaji", "english"):
        alt = named.get(key)
        if alt and alt.casefold() != default.casefold():
            return f"{default} ({alt})"
    return default


@dataclass
class Credits:
    producers: list[str] = field(default_factory=list)
    producer_aliases: list[str] = field(default_factory=list)
    vocalists: list[str] = field(default_factory=list)


def credits(item: dict) -> Credits:
    out = Credits()
    for a in item.get("artists") or []:
        if not isinstance(a, dict):
            continue
        art = a.get("artist") or {}
        name = (art.get("name") or a.get("name") or "").strip()
        if not name:
            continue
        cats = str(a.get("categories") or "").lower()
        if "vocalist" in cats:
            out.vocalists.append(name)
        elif "producer" in cats or "circle" in cats:
            out.producers.append(name)
            out.producer_aliases += _split_names(art.get("additionalNames"))
    out.producers, out.vocalists = _unique(out.producers), _unique(out.vocalists)
    out.producer_aliases = [a for a in _unique(out.producer_aliases) if a.casefold() not in {p.casefold() for p in out.producers}]
    return out


def _artist_line(item: dict, cr: Credits) -> str:
    line = (item.get("artistString") or "").strip()
    if not line:
        line = ", ".join(cr.producers)
        if cr.vocalists:
            line += " feat. " + ", ".join(cr.vocalists)
    if cr.producer_aliases:
        line += f" ({', '.join(cr.producer_aliases)})"
    return line


def _album(item: dict) -> str | None:
    for a in item.get("albums") or []:
        if isinstance(a, dict) and (a.get("name") or "").strip():
            return a["name"].strip()
    return None


def album_entries(item: dict) -> list[dict]:
    out = []
    for a in item.get("albums") or []:
        if not isinstance(a, dict) or not (a.get("name") or "").strip():
            continue
        rel = a.get("releaseDate") if isinstance(a.get("releaseDate"), dict) else {}
        year = rel.get("year") if isinstance(rel.get("year"), int) else None
        date = None
        if year:
            date = f"{year:04d}"
            if isinstance(rel.get("month"), int):
                date += f"-{rel['month']:02d}"
                if isinstance(rel.get("day"), int):
                    date += f"-{rel['day']:02d}"
        out.append({"name": a["name"].strip(), "disc_type": str(a.get("discType") or ""), "year": year, "date": date,
                    "artist": str(a.get("artistString") or ""), "id": a.get("id"), "has_cover": bool(a.get("coverPictureMime"))})
    return out


def artist_pictures(item: dict) -> list[dict]:
    out = []
    for a in item.get("artists") or []:
        art = a.get("artist") if isinstance(a, dict) else None
        if not isinstance(art, dict) or not art.get("pictureMime") or not isinstance(art.get("id"), int):
            continue
        name = (art.get("name") or a.get("name") or "").strip()
        if not name:
            continue
        cats = str(a.get("categories") or "").lower()
        out.append({"id": art["id"], "name": name, "aliases": _split_names(art.get("additionalNames")),
                    "category": "vocalist" if "vocalist" in cats else "producer" if ("producer" in cats or "circle" in cats) else "other"})
    out.sort(key=lambda x: 0 if x["category"] == "producer" else 1 if x["category"] == "other" else 2)
    return out


def _year(item: dict) -> int | None:
    m = re.match(r"(\d{4})", str(item.get("publishDate") or ""))
    return int(m.group(1)) if m else None


def lyric_stats(item: dict) -> tuple[int, str | None]:
    orig = _pick(lyric_entries(item), "original", prefer=("ja",))
    if orig is None:
        return 0, None
    n = sum(1 for l in _lines(orig["value"]) if l)
    codes = _codes(orig)
    return n, (codes[0] if codes else None)


def candidate_from_item(item: dict, provider: str = "vocadb") -> Candidate:
    cr = credits(item)
    lines, lang = lyric_stats(item)
    entries = [
        {"type": _kind(e), "codes": _codes(e), "value": e["value"]}
        for e in lyric_entries(item)
    ]
    summary = []
    if cr.producers:
        summary.append("producers: " + ", ".join(cr.producers + cr.producer_aliases))
    if cr.vocalists:
        summary.append("vocalists: " + ", ".join(cr.vocalists))
    names = [n for n in all_names(item)]
    summary.append("names: " + " | ".join(names[:6]))
    return Candidate(
        provider=provider,
        id=str(item.get("id", "")),
        title=_display_title(item),
        artist=_artist_line(item, cr),
        album=_album(item),
        duration=float(item["lengthSeconds"]) if item.get("lengthSeconds") else None,
        synced=False,
        extra={
            "song_id": item.get("id"),
            "names": names,
            "producers": cr.producers,
            "producer_aliases": cr.producer_aliases,
            "vocalists": cr.vocalists,
            "year": _year(item),
            "albums": album_entries(item),
            "artist_pictures": artist_pictures(item),
            "song_type": item.get("songType"),
            "lyrics": entries,
            "lines": lines,
            "language": lang,
            "summary": "; ".join(summary),
        },
    )


def _lines(text: str) -> list[str]:
    return [l.strip() for l in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")]


def _pick(entries: list[dict], kind: str, prefer: tuple[str, ...] = ()) -> dict | None:
    cands = [e for e in entries if _kind(e) == kind]
    for code in prefer:
        for e in cands:
            if code in _codes(e):
                return e
    return cands[0] if cands else None


def _stanzas(lines: list[str]) -> list[list[str]]:
    out, cur = [], []
    for l in lines:
        if l:
            cur.append(l)
        elif cur:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


_SEPARATOR = re.compile(r"\u3000")
_FOOTNOTE = re.compile(r"\[\d{1,3}\]")


def _can_split(line: str) -> bool:
    return bool(_SEPARATOR.search(line.strip()))


def _norm_latin(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _anchors_agree(original: list[str], values: list[str]) -> bool:
    for o, v in zip(original, values):
        if not CJK.search(o) and not re.search(r"[\u3040-\u30ff\uac00-\ud7af]", o) and len(_norm_latin(o)) >= 6:
            if _norm_latin(o) != _norm_latin(v):
                return False
    return True


def _fit_region(o_st: list[list[int]], t_st: list[list[str]], original: list[str], whole: bool, lenient: bool):
    n = sum(len(g) for g in o_st)
    m = sum(len(g) for g in t_st)
    ids = [i for g in o_st for i in g]
    if n == m and not any(_can_split(original[i]) for i in ids):
        same_layout = [len(g) for g in o_st] == [len(g) for g in t_st]
        if same_layout or len(o_st) <= 1 or len(t_st) <= 1 or (lenient and not whole):
            return list(zip(ids, [v for g in t_st for v in g]))
        return []
    out = []
    oi = 0
    for rows in t_st:
        if oi >= len(o_st):
            break
        start = oi
        group = [o_st[oi]]
        oi += 1
        while True:
            k = sum(len(g) for g in group)
            splits = sum(_can_split(original[i]) for g in group for i in g)
            if k == len(rows) or (k < len(rows) <= k + splits):
                break
            if k + splits < len(rows) and oi < len(o_st):
                group.append(o_st[oi])
                oi += 1
                continue
            group = None
            oi = start + 1
            break
        if group is None:
            continue
        gids = [i for g in group for i in g]
        extra = len(rows) - len(gids)
        if extra:
            splittable = [i for i in gids if _can_split(original[i])]
            if len(splittable) != extra:
                continue
            take = iter(rows)
            for i in gids:
                out.append((i, " ".join([next(take), next(take)]) if i in splittable else next(take)))
        else:
            out.extend(zip(gids, rows))
    return out


def align(original: list[str], other: list[str], anchors: bool = False) -> list[str | None]:
    result: list[str | None] = [None] * len(original)
    o_st: list[list[int]] = []
    cur: list[int] = []
    for i, l in enumerate(original):
        if l:
            cur.append(i)
        elif cur:
            o_st.append(cur)
            cur = []
    if cur:
        o_st.append(cur)
    t_st = [[_FOOTNOTE.sub("", l).strip() for l in st] for st in _stanzas(other)]
    if not o_st or not t_st:
        return result

    def cums(st):
        out, total = [], 0
        for g in st:
            total += len(g)
            out.append(total)
        return out

    oc, tc = cums(o_st), cums(t_st)
    common = sorted(set(oc) & set(tc))
    if any(_can_split(l) for l in original if l):
        common = []
    oi = ti = 0
    for edge in common:
        oj = oc.index(edge) + 1
        tj = tc.index(edge) + 1
        whole = oi == 0 and oj == len(o_st) and ti == 0 and tj == len(t_st)
        placed = _fit_region(o_st[oi:oj], t_st[ti:tj], original, whole, anchors)
        if placed and (not anchors or _anchors_agree([original[i] for i, _ in placed], [v for _, v in placed])):
            for i, v in placed:
                result[i] = v
        oi, ti = oj, tj
    if oi < len(o_st) and ti < len(t_st):
        placed = _fit_region(o_st[oi:], t_st[ti:], original, whole=(oi == 0 and ti == 0), lenient=anchors)
        if placed and (not anchors or _anchors_agree([original[i] for i, _ in placed], [v for _, v in placed])):
            for i, v in placed:
                result[i] = v
    return result


def _best_aligned(entries: list[dict], kind: str | None, original: list[str], anchors: bool = False) -> list[str | None] | None:
    blocks = [e for e in entries if kind is None or _kind(e) == kind]
    best, best_n = None, 0
    for e in blocks:
        got = align(original, _lines(e["value"]), anchors)
        n = sum(v is not None for v in got)
        if n > best_n:
            best, best_n = got, n
    return best


def entries_to_doc(entries: list[dict], source: str = "vocadb") -> LyricsDoc:
    orig = _pick(entries, "original", prefer=("ja",))
    if orig is None:
        raise ProviderError(f"{source}: song has no original lyrics")
    original = _lines(orig["value"])
    while original and not original[-1]:
        original.pop()
    while original and not original[0]:
        original.pop(0)
    cleaned: list[str] = []
    for l in original:
        if l or (cleaned and cleaned[-1]):
            cleaned.append(l)
    original = cleaned
    texts = [l for l in original if l]
    cjk = sum(bool(CJK.search(t)) for t in texts)
    latin = not (texts and cjk >= 0.4 * len(texts))
    romaji = [None] * len(original)
    trans = [None] * len(original)
    if not latin:
        best = _best_aligned(entries, "romanized", original, anchors=True)
        if best is not None:
            romaji = best
        english = [e for e in entries if _kind(e) == "translation" and "en" in (_codes(e) or ["en"])]
        best = _best_aligned(english, None, original)
        if best is not None:
            trans = best
    lines = []
    for text, r, t in zip(original, romaji, trans):
        if not text:
            lines.append(LyricLine(None, ""))
        else:
            lines.append(LyricLine(None, text, r if r and r != text else None, t if t and t != text else None))
    codes = _codes(orig)
    return LyricsDoc(lines=lines, synced=False, source=source, language=codes[0] if codes else None)


@dataclass
class Enrichment:
    vocadb_id: int | None
    title_aliases: list[str]
    producers: list[str]
    artist_aliases: list[str]
    vocalists: list[str]
    album: str | None
    year: int | None


def enrichment(candidate: Candidate) -> Enrichment:
    x = candidate.extra or {}
    return Enrichment(
        vocadb_id=x.get("song_id") if isinstance(x.get("song_id"), int) else (int(candidate.id) if str(candidate.id).isdigit() else None),
        title_aliases=list(x.get("names") or []),
        producers=list(x.get("producers") or []),
        artist_aliases=list(x.get("producer_aliases") or []),
        vocalists=list(x.get("vocalists") or []),
        album=candidate.album,
        year=x.get("year"),
    )


def enrich_query(query: TrackQuery, candidate: Candidate) -> TrackQuery:
    e = enrichment(candidate)
    return TrackQuery(
        titles=_unique([*query.titles, *e.title_aliases]),
        artists=_unique([*e.producers, *e.artist_aliases, *query.artists, *e.vocalists]),
        album=query.album or e.album,
        duration=query.duration,
    )


class VocaDbProvider(Provider):
    name = "vocadb"
    priority = 15
    capabilities = frozenset({"plain", "romaji", "translation", "metadata"})

    def __init__(
        self,
        http: HttpClient,
        base_url: str = DEFAULT_BASE_URL,
        ttl: float | None = None,
        max_searches: int = 4,
        max_results: int = 10,
    ) -> None:
        self.http, self.base_url, self.ttl = http, base_url.rstrip("/"), ttl
        self.max_searches, self.max_results = max_searches, max_results
        self.last_note = ""

    def _get(self, path: str, **params):
        try:
            return self.http.get_json(self.base_url + path, params=params or None, ttl=self.ttl, none_on_404=True)
        except HttpError as exc:
            raise ProviderError(f"{self.name}: {exc}") from exc

    @staticmethod
    def _search_texts(query: TrackQuery) -> list[str]:
        out = []
        for t in query.titles:
            st = search_title(t)
            out += [st, noaccent(st)]
        return _unique(out)

    def _songs(self, text: str) -> list[dict]:
        data = self._get(
            "/api/songs", query=text, nameMatchMode="Auto", fields=FIELDS, lang="Default",
            maxResults=self.max_results, sort="RatingScore", songTypes="Original,Remaster",
        )
        items = data.get("items") if isinstance(data, dict) else None
        return [i for i in (items or []) if isinstance(i, dict)]

    def _collect(self, query: TrackQuery) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set[str] = set()
        returned = 0
        for text in self._search_texts(query)[: self.max_searches]:
            fresh = []
            items = self._songs(text)
            returned += len(items)
            for item in items:
                cand = candidate_from_item(item, self.name)
                if cand.id and cand.id not in seen:
                    seen.add(cand.id)
                    fresh.append(cand)
            out += fresh
            if any(score_candidate(query, c).accepted for c in fresh):
                break
        self.last_note = f"{returned} song(s) returned by VocaDB" if returned else "VocaDB returned no songs"
        return out[: self.max_results]

    def search(self, query: TrackQuery) -> list[Candidate]:
        songs = self._collect(query)
        with_lyrics = [c for c in songs if c.extra.get("lyrics")]
        if not with_lyrics:
            plausible = [m.candidate for m in rank(query, songs)][:2]
            for cand in plausible:
                item = self._get(f"/api/songs/{cand.id}", fields="Lyrics", lang="Default")
                if isinstance(item, dict) and has_lyrics(item):
                    cand.extra["lyrics"] = [
                        {"type": _kind(e), "codes": _codes(e), "value": e["value"]} for e in lyric_entries(item)
                    ]
                    cand.extra["lines"], cand.extra["language"] = lyric_stats(item)
                    with_lyrics.append(cand)
            if not with_lyrics and songs:
                self.last_note += (
                    f"; none has lyrics ({len(songs)} candidate song(s): "
                    + (", ".join(f"{c.title} [{c.id}]" for c in songs[:5]) or "-") + ")"
                )
        return with_lyrics

    def find_songs(self, query: TrackQuery) -> list[Candidate]:
        return self._collect(query)

    def fetch(self, candidate: Candidate) -> LyricsDoc:
        entries = (candidate.extra or {}).get("lyrics")
        if not entries:
            item = self._get(f"/api/songs/{candidate.id}", fields="Lyrics", lang="Default")
            if not isinstance(item, dict) or not has_lyrics(item):
                raise ProviderError(f"{self.name}: no lyrics for song {candidate.id}")
            entries = [
                {"type": _kind(e), "codes": _codes(e), "value": e["value"]} for e in lyric_entries(item)
            ]
        norm = [{"translationType": e.get("type"), "cultureCodes": e.get("codes"), "value": e.get("value")} for e in entries]
        return entries_to_doc(norm, self.name)
