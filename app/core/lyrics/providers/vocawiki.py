from __future__ import annotations

import logging
import re

from app.core.http import HttpClient, HttpError
from app.core.lyrics.base import Candidate, Provider, ProviderError, TrackQuery
from app.core.lyrics.match import split_credit
from app.core.lyrics.textutil import search_title
from app.core.models import LyricLine, LyricsDoc

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://vocaloidlyrics.miraheze.org"
CJK = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
_TABLE = re.compile(r"\{\|[^\n]*lyrics table[^\n]*\n(.*?)\n\|\}", re.S | re.I)
_SHARED = re.compile(r"\{\{\s*shared\s*\}\}", re.I)
_LANGUAGE = re.compile(r"\|\s*language\s*=\s*([^\n|}]*)", re.I)
_LANGUAGE_CODES = (("japan", "ja"), ("english", "en"), ("korea", "ko"), ("chinese", "zh"))

Row = tuple[str, str, str]
BLANK: Row = ("", "", "")


def norm(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", text or "").lower()


_REF = re.compile(r"<ref\b[^>/]*?/\s*>|<ref\b[^>]*>.*?</ref\s*>", re.S | re.I)
_RUBY = re.compile(r"\{\{\s*ruby\s*\|\s*([^|{}]*?)\s*\|[^{}]*\}\}", re.I)


def clean_cell(text: str) -> str:
    text = _REF.sub("", text)
    text = _RUBY.sub(r"\1", text)
    text = _SHARED.sub("", text)
    text = re.sub(r"\{\{[^{}]*\}\}", "", text)
    text = re.sub(r"\[(?:https?:)?//[^\s\]]+\s+([^\]]*)\]", r"\1", text)
    text = re.sub(r"\[(?:https?:)?//[^\s\]]+\]", "", text)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return text.replace("'''", "").replace("''", "").strip()


def has_lyrics_table(wikitext: str | None) -> bool:
    return bool(wikitext) and "lyrics table" in wikitext.lower()


def parse_rows(wikitext: str) -> list[Row] | None:
    m = _TABLE.search(wikitext or "")
    if not m:
        return None
    out: list[Row] = []
    table = _REF.sub("", m.group(1))
    for chunk in re.split(r"\n\|-[^\n]*", "\n" + table):
        lines = [l for l in chunk.strip("\n").split("\n") if l.startswith("|") and not l.startswith("|+")]
        if not lines:
            continue
        cells = [c for l in lines for c in l[1:].split("||")]
        if len(cells) == 1 and re.fullmatch(r"\s*<br\s*/?>\s*", cells[0]):
            out.append(BLANK)
            continue
        shared = bool(_SHARED.search(cells[0]))
        cl = [clean_cell(c) for c in cells]
        jp = cl[0]
        rom = cl[1] if len(cl) > 1 else jp
        en = cl[2] if len(cl) > 2 else ""
        if shared:
            rom = en = jp
        out.append((jp, rom, en))
    while out and out[-1] == BLANK:
        out.pop()
    while out and out[0] == BLANK:
        out.pop(0)
    return out


def page_language(wikitext: str) -> str:
    m = _LANGUAGE.search(wikitext or "")
    return m.group(1).strip().lower() if m else ""


def language_code(raw: str) -> str | None:
    return next((code for key, code in _LANGUAGE_CODES if key in raw), None)


def is_latin_song(rows: list[Row], raw_language: str) -> bool:
    if "japan" in raw_language:
        return False
    if "english" in raw_language:
        return True
    firsts = [r[0] for r in rows if r[0]]
    cjk = sum(bool(CJK.search(t)) for t in firsts)
    return not (firsts and cjk >= 0.4 * len(firsts))


def rows_to_doc(rows: list[Row], wikitext: str = "", source: str = "vocawiki") -> LyricsDoc:
    raw = page_language(wikitext)
    latin = is_latin_song(rows, raw)
    lines: list[LyricLine] = []
    for row in rows:
        jp, rom, en = row
        if not jp:
            lines.append(LyricLine(None, ""))
        elif latin:
            text = next((c for c in row if c and not CJK.search(c)), jp)
            lines.append(LyricLine(None, text))
        else:
            lines.append(LyricLine(None, jp, rom if rom and rom != jp else None, en if en and en != jp else None))
    return LyricsDoc(lines=lines, synced=False, source=source, language=language_code(raw))


def parse_page(wikitext: str, source: str = "vocawiki") -> LyricsDoc | None:
    rows = parse_rows(wikitext)
    return rows_to_doc(rows, wikitext, source) if rows else None


class VocaWikiProvider(Provider):
    name = "vocawiki"
    priority = 10
    capabilities = frozenset({"plain", "romaji", "translation"})

    def __init__(
        self,
        http: HttpClient,
        base_url: str = DEFAULT_BASE_URL,
        ttl: float | None = None,
        max_pages: int = 8,
    ) -> None:
        self.http, self.base_url, self.ttl, self.max_pages = http, base_url.rstrip("/"), ttl, max_pages

    def _api(self, **params):
        params["format"] = "json"
        try:
            return self.http.get_json(self.base_url + "/w/api.php", params=params, ttl=self.ttl)
        except HttpError as exc:
            raise ProviderError(f"{self.name}: {exc}") from exc

    def _wikitext(self, page: str) -> str | None:
        data = self._api(action="parse", page=page, prop="wikitext", redirects=1)
        try:
            text = data["parse"]["wikitext"]
            return text["*"] if isinstance(text, dict) else text
        except (KeyError, TypeError):
            return None

    def _page_titles(self, q: str) -> list[str]:
        data = self._api(action="query", list="prefixsearch", pssearch=q, pslimit=10) or {}
        hits = [h["title"] for h in data.get("query", {}).get("prefixsearch", [])]
        if not hits:
            data = self._api(action="query", list="search", srsearch=q, srlimit=10, srwhat="title") or {}
            hits = [h["title"] for h in data.get("query", {}).get("search", [])]
        return hits

    @staticmethod
    def _artist_names(query: TrackQuery) -> list[str]:
        names: list[str] = []
        for credit in query.artists:
            names += [credit, *split_credit(credit)]
        seen, out = set(), []
        for n in names:
            key = norm(n)
            if key and key not in seen:
                seen.add(key)
                out.append(n)
        return out

    @staticmethod
    def _page_ok(page: str, q: str, artists: list[str]) -> bool:
        if not norm(q) or norm(q) not in norm(page):
            return False
        if "/" in page and artists:
            suffix = norm(page.rsplit("/", 1)[1])
            return bool(suffix) and any(suffix in norm(a) or norm(a) in suffix for a in artists)
        return True

    def search(self, query: TrackQuery) -> list[Candidate]:
        artists = self._artist_names(query)
        qs, seen = [], set()
        for t in query.titles:
            q = search_title(t)
            if q and q.casefold() not in seen:
                seen.add(q.casefold())
                qs.append(q)
        for q in qs:
            pages = [p for p in dict.fromkeys(self._page_titles(q)) if self._page_ok(p, q, artists)]
            found: list[tuple[bool, Candidate]] = []
            for page in pages[: self.max_pages]:
                text = self._wikitext(page)
                if not has_lyrics_table(text):
                    continue
                rows = parse_rows(text) or []
                suffix = page.rsplit("/", 1)[1] if "/" in page else ""
                verified = suffix or next((a for a in artists if norm(a) in norm(text)), "")
                found.append((
                    bool(verified),
                    Candidate(
                        provider=self.name,
                        id=page,
                        title=page.rsplit("/", 1)[0] if "/" in page else page,
                        artist=verified,
                        extra={"page": page, "language": language_code(page_language(text)), "lines": len(rows)},
                    ),
                ))
            if found:
                found.sort(key=lambda x: not x[0])
                return [c for _, c in found]
        return []

    def fetch(self, candidate: Candidate) -> LyricsDoc:
        page = candidate.extra.get("page") or candidate.id
        text = self._wikitext(page)
        if not has_lyrics_table(text):
            raise ProviderError(f"{self.name}: page '{page}' has no lyrics table")
        doc = parse_page(text, source=self.name)
        if doc is None:
            raise ProviderError(f"{self.name}: lyrics table on '{page}' has no lines")
        return doc
