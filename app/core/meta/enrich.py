from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field

from app.core.http import HttpClient, HttpError
from app.core.lyrics import match
from app.core.lyrics.base import Candidate, ProviderError, TrackQuery
from app.core.models import TrackMeta

log = logging.getLogger(__name__)

VOCADB_COVER = "https://vocadb.net/Album/CoverPicture/{}"
CJK = re.compile(r"[぀-ヿ一-鿿]")
SOURCE_ORDER = {"ytm": 0, "itunes": 1, "musicbrainz": 2, "vocadb": 3}
KIND_ORDER = {"album": 0, "ep": 1, "single": 2, "other": 3, "compilation": 9}
COMPILATION_WORDS = ("best of", "the best", "best hits", "greatest hits", "collection", "compilation", "anthology", "hits",
                     "sampler", "ベスト", "全曲集", "コンピ", "セレクション", "selection", "various artists")


@dataclass
class AlbumCandidate:
    name: str
    source: str
    kind: str = "album"
    year: int | None = None
    track_no: int | None = None
    track_total: int | None = None
    artist: str = ""
    ref: str = ""
    cover_url: str | None = None
    lists_song: bool = True
    date: str | None = None


@dataclass
class AlbumChoice:
    album: AlbumCandidate | None
    name: str | None
    reason: str
    fallback: bool = False


@dataclass
class EnrichReport:
    notes: list[str] = field(default_factory=list)
    candidates: list[AlbumCandidate] = field(default_factory=list)
    choice: AlbumChoice | None = None
    sources_used: list[str] = field(default_factory=list)
    artist_pictures: list[dict] = field(default_factory=list)


def _loose(text: str) -> str:
    return re.sub(r"[^\w]+", " ", unicodedata.normalize("NFKC", text or "").casefold()).strip()


def album_key(name: str) -> str:
    k = _loose(name)
    k = re.sub(r"\b(single|ep|deluxe edition|deluxe|remastered)\b", " ", k)
    return re.sub(r"\s+", " ", k).strip()


def looks_like_compilation(name: str, artist: str = "") -> bool:
    if _loose(artist) in match.GENERIC_ARTISTS:
        return True
    loose = _loose(name)
    for w in COMPILATION_WORDS:
        lw = _loose(w)
        if (f" {lw} " in f" {loose} ") if lw.isascii() else (lw in loose):
            return True
    return False


def kind_from_name(name: str, declared: str = "") -> str:
    d = (declared or "").strip().lower()
    if d in ("album", "single", "ep", "compilation"):
        return d
    if d.startswith("compil") or d in ("split", "splitalbum"):
        return "compilation"
    n = (name or "").strip().lower()
    if n.endswith(" - single") or n.endswith("(single)"):
        return "single"
    if n.endswith(" - ep") or n.endswith("(ep)"):
        return "ep"
    return "other" if d in ("fanmade", "instrumental", "other", "unknown", "video", "artbook", "game") else "album"


def date_key(c: AlbumCandidate) -> tuple[int, int, int]:
    m = re.match(r"(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?", c.date or "")
    if m:
        return int(m.group(1)), int(m.group(2) or 99), int(m.group(3) or 99)
    return (c.year or 9999), 99, 99


def finish(c: AlbumCandidate) -> AlbumCandidate:
    if c.kind != "compilation" and looks_like_compilation(c.name, c.artist):
        c.kind = "compilation"
    return c


def _query(meta: TrackMeta) -> TrackQuery:
    titles = [meta.title] if meta.title else []
    return TrackQuery(titles=titles, artists=list(meta.artists), duration=meta.duration)


def _best(query: TrackQuery, cands: list[Candidate]) -> Candidate | None:
    ranked = match.rank(query, cands)
    return ranked[0].candidate if ranked else None


def ytm_candidate(meta: TrackMeta) -> AlbumCandidate | None:
    if not meta.album:
        return None
    return finish(AlbumCandidate(meta.album, "ytm", kind_from_name(meta.album, meta.album_type or ""), meta.year, meta.track_no,
                                 meta.track_total, meta.album_artist or "", meta.album_id or ""))


def vocadb_lookup(http: HttpClient, meta: TrackMeta, ttl: float | None = None):
    from app.core.lyrics.providers.vocadb import VocaDbProvider

    prov = VocaDbProvider(http, ttl=ttl)
    cand = _best(_query(meta), prov.find_songs(_query(meta)))
    if cand is None:
        return None, []
    out = []
    for a in (cand.extra or {}).get("albums") or []:
        out.append(finish(AlbumCandidate(a["name"], "vocadb", kind_from_name(a["name"], a.get("disc_type", "")), a.get("year"),
                                         date=a.get("date"), artist=a.get("artist", ""), ref=str(a.get("id") or ""),
                                         cover_url=VOCADB_COVER.format(a["id"]) if a.get("id") and a.get("has_cover") else None)))
    return cand, out


def _iso_year(text) -> int | None:
    m = re.match(r"(\d{4})", str(text or ""))
    return int(m.group(1)) if m else None


def itunes_lookup(http: HttpClient, meta: TrackMeta, countries: tuple[str, ...] | None = None, ttl: float | None = None):
    countries = countries or (("jp", "us") if CJK.search(meta.title + " ".join(meta.artists)) else ("us",))
    term = " ".join([meta.title, *(meta.artists[:1])]).strip()
    query = _query(meta)
    out: list[AlbumCandidate] = []
    for cc in countries:
        data = http.get_json("https://itunes.apple.com/search", params={"term": term, "media": "music", "entity": "song",
                                                                        "limit": "10", "country": cc}, ttl=ttl)
        for item in (data or {}).get("results") or []:
            if not isinstance(item, dict) or not item.get("trackName") or not item.get("collectionName"):
                continue
            cand = Candidate("itunes", str(item.get("trackId", "")), item["trackName"], item.get("artistName", ""),
                             duration=(item["trackTimeMillis"] / 1000.0) if item.get("trackTimeMillis") else None)
            if not match.score_candidate(query, cand).accepted:
                continue
            art = item.get("artworkUrl100") or ""
            out.append(finish(AlbumCandidate(
                item["collectionName"].strip(), "itunes", kind_from_name(item["collectionName"]), _iso_year(item.get("releaseDate")),
                item.get("trackNumber") if isinstance(item.get("trackNumber"), int) else None,
                item.get("trackCount") if isinstance(item.get("trackCount"), int) else None,
                item.get("collectionArtistName") or item.get("artistName") or "", str(item.get("collectionId", "")),
                re.sub(r"/\d+x\d+bb", "/1200x1200bb", art) if art else None)))
    return out


MB_VERSION_WORDS = ("pre-release", "prerelease", "demo", "wip", "live", "remix", "instrumental", "acoustic", "karaoke", "cover", "arrange",
                    "arrangement", "version", "ver.", "edit", "mix")
MB_SKIP_SECONDARY = {"demo", "live", "remix", "dj-mix", "mixtape/street", "soundtrack", "interview", "spokenword", "audiobook",
                     "audio drama", "field recording", "remix", "karaoke"}


def _mb_same_recording(wanted: str, found: str) -> bool:
    w, f = _loose(wanted), _loose(found)
    return not any(
        (f" {_loose(v)} " in f" {f} ") and (f" {_loose(v)} " not in f" {w} ") for v in MB_VERSION_WORDS if _loose(v)
    )


def musicbrainz_lookup(http: HttpClient, meta: TrackMeta, ttl: float | None = None):
    q = f'recording:"{meta.title}"' + (f' AND artist:"{meta.artists[0]}"' if meta.artists else "")
    data = http.get_json("https://musicbrainz.org/ws/2/recording", params={"query": q, "fmt": "json", "limit": "5"}, ttl=ttl)
    query = _query(meta)
    cands = []
    for rec in (data or {}).get("recordings") or []:
        if not isinstance(rec, dict) or not rec.get("title") or not _mb_same_recording(meta.title, rec["title"]):
            continue
        credit = ", ".join((c.get("name") or (c.get("artist") or {}).get("name") or "") for c in rec.get("artist-credit") or [] if isinstance(c, dict))
        cands.append(Candidate("musicbrainz", str(rec.get("id", "")), rec["title"], credit,
                               duration=(rec["length"] / 1000.0) if rec.get("length") else None, extra={"rec": rec}))
    ranked = match.rank(query, cands)
    if not ranked:
        return None, []
    with_releases = [m.candidate for m in ranked if m.candidate.extra["rec"].get("releases")]
    mbid = (with_releases[0] if with_releases else ranked[0].candidate).id or None
    out: list[AlbumCandidate] = []
    for m in ranked:
        for rel in m.candidate.extra["rec"].get("releases") or []:
            if not isinstance(rel, dict) or not rel.get("title") or rel.get("status") not in (None, "Official"):
                continue
            rg = rel.get("release-group") or {}
            secondary = [str(x).lower() for x in rg.get("secondary-types") or []]
            if set(secondary) & MB_SKIP_SECONDARY:
                continue
            primary = str(rg.get("primary-type") or "").lower()
            kind = "compilation" if "compilation" in secondary else (primary if primary in ("album", "single", "ep") else "other")
            no = total = None
            media = [x for x in rel.get("media") or [] if isinstance(x, dict)]
            if media:
                tracks = media[0].get("track") or []
                num = str((tracks[0] or {}).get("number", "")) if tracks and isinstance(tracks[0], dict) else ""
                no = int(num) if num.isdigit() else None
                total = media[0].get("track-count") if isinstance(media[0].get("track-count"), int) else None
            date = str(rel.get("date") or "") or None
            out.append(finish(AlbumCandidate(rel["title"].strip(), "musicbrainz", kind, _iso_year(date), no, total,
                                             ", ".join(c.get("name", "") for c in rel.get("artist-credit") or [] if isinstance(c, dict)),
                                             str(rel.get("id", "")), date=date)))
    return mbid, out


def dedupe(cands: list[AlbumCandidate]) -> list[AlbumCandidate]:
    seen, out = set(), []
    for c in cands:
        key = (c.source, _loose(c.name), c.kind, c.date or c.year, c.track_no, c.track_total)
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def choose_album(current: AlbumCandidate | None, candidates: list[AlbumCandidate], title: str = "",
                 single_album_suffix: bool = False) -> AlbumChoice:
    if current is not None and current.kind != "compilation":
        same = [c for c in candidates if album_key(c.name) == album_key(current.name)]
        years = [c.year for c in same if c.year]
        if current.year is None and years:
            current.year = min(years)
        agree = len({c.source for c in same})
        return AlbumChoice(current, current.name, "kept the album of the YouTube Music track" + (f" ({agree} other source(s) agree)" if agree else ""))
    pool = [c for c in candidates if c.kind != "compilation" and c.lists_song]
    if pool:
        groups: dict[str, list[AlbumCandidate]] = {}
        for c in pool:
            groups.setdefault(album_key(c.name), []).append(c)

        def rank_group(items: list[AlbumCandidate]):
            return (min(date_key(c) for c in items), -len({c.source for c in items}), min(KIND_ORDER.get(c.kind, 5) for c in items))

        best_items = min(groups.values(), key=rank_group)
        earliest = min(best_items, key=date_key)
        best_items.sort(key=lambda c: SOURCE_ORDER.get(c.source, 9))
        pick = next((c for c in best_items if c.track_no), best_items[0])
        if pick.year is None or (earliest.year and earliest.year < pick.year):
            pick.year = earliest.year or pick.year
        why = "the original release (earliest non-compilation, " + (earliest.date or str(earliest.year or "date unknown")) + ")"
        if current is not None:
            why = f"the YouTube Music album '{current.name}' is a compilation; chose {why}"
        return AlbumChoice(pick, pick.name, why + f", {len({c.source for c in best_items})} source(s)")
    if current is not None:
        return AlbumChoice(current, current.name, "only a compilation was found; kept it")
    name = (title or "").strip() or None
    if name and single_album_suffix:
        name += " - Single"
    return AlbumChoice(None, name, "no album found; the title is used as the album", fallback=True)


def apply_choice(meta: TrackMeta, choice: AlbumChoice) -> None:
    album = choice.album
    previous = meta.album
    meta.album = choice.name
    if album is None:
        meta.track_no = meta.track_total = None
        meta.album_type = "single" if choice.fallback else meta.album_type
        return
    if album.source != "ytm" or album_key(previous or "") != album_key(album.name):
        meta.track_no, meta.track_total = album.track_no, album.track_total
    meta.album_type = album.kind
    meta.year = album.year or meta.year
    if album.source == "ytm":
        meta.album_id = album.ref or meta.album_id
    else:
        meta.album_id = None
        lead = (match.split_credit(album.artist) or [None])[0]
        meta.album_artist = None if not lead or _loose(lead) in match.GENERIC_ARTISTS else lead
    if album.cover_url and not meta.cover_url:
        meta.cover_url = album.cover_url


def enrich(meta: TrackMeta, http: HttpClient, *, sources=("vocadb", "musicbrainz", "itunes"), single_album_suffix: bool = False,
           ttl: float | None = None) -> EnrichReport:
    report = EnrichReport()
    current = ytm_candidate(meta)
    cands: list[AlbumCandidate] = [current] if current else []
    for name in sources:
        try:
            if name == "vocadb":
                song, found = vocadb_lookup(http, meta, ttl)
                if song is not None:
                    x = song.extra or {}
                    meta.vocadb_id = meta.vocadb_id or x.get("song_id")
                    meta.producers = meta.producers or list(x.get("producers") or [])
                    meta.vocalists = meta.vocalists or list(x.get("vocalists") or [])
                    report.artist_pictures = list(x.get("artist_pictures") or [])
                    if not found and song.album:
                        found = [finish(AlbumCandidate(song.album, "vocadb", kind_from_name(song.album), x.get("year")))]
                    report.sources_used.append("vocadb")
                else:
                    report.notes.append("vocadb: song not found")
            elif name == "musicbrainz":
                mbid, found = musicbrainz_lookup(http, meta, ttl)
                meta.mbid = meta.mbid or mbid
                (report.sources_used.append(name) if mbid else report.notes.append("musicbrainz: recording not found"))
            elif name == "itunes":
                found = itunes_lookup(http, meta, ttl=ttl)
                (report.sources_used.append(name) if found else report.notes.append("itunes: song not found"))
            else:
                continue
            cands += found
        except (HttpError, ProviderError, ValueError, KeyError, TypeError) as exc:
            report.notes.append(f"{name}: {exc}")
            log.warning("enrichment source %s failed: %s", name, exc)
    cands = dedupe(cands)
    report.candidates = cands
    report.choice = choose_album(current, [c for c in cands if c is not current], meta.title, single_album_suffix)
    apply_choice(meta, report.choice)
    return report
