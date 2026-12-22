from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from app.core.lyrics.match import split_credit

VOCALISTS = {
    "hatsune miku", "miku", "初音ミク", "ミク", "kagamine rin", "rin", "鏡音リン", "kagamine len", "len", "鏡音レン",
    "megurine luka", "luka", "巡音ルカ", "gumi", "megpoid", "kaito", "meiko", "flower", "ia", "cul", "v flower",
    "kafu", "可不", "kamitsubaki kafu", "otomachi una", "音街ウナ", "yuzuki yukari", "結月ゆかり", "synthesizer v",
    "gackpoid", "oliver", "fukase", "kasane teto", "重音テト", "teto", "sekai", "セカイ", "初音ミク・セカイ",
}
NOISE_WORDS = (
    "official", "mv", "m/v", "pv", "music video", "lyric video", "lyrics video", "audio", "video", "hd", "4k", "1080p",
    "original song", "original", "full", "full ver", "オリジナル", "オリジナル曲", "公式", "原創", "mv full", "visualizer",
    "official audio", "official video", "official music video", "official lyric video", "提供", "ボカロオリジナル曲",
    "vocaloid", "ボカロ", "vocaloid original", "novel", "english sub", "eng sub", "subbed", "lyrics", "歌詞", "歌词",
)
_BRACKETS = re.compile(r"【([^】]*)】|\[([^\]]*)\]|［([^］]*)］")
_PAREN = re.compile(r"\(([^)]*)\)|（([^）]*)）")
_FEAT_IN = re.compile(r"^\s*(?:feat\.?|ft\.?|featuring|with)\s+(.+)$", re.I)
_TOPIC = re.compile(r"\s*[-–—]\s*Topic\s*$", re.I)
_CHANNEL_SUFFIX = re.compile(r"\s*(?:VEVO|Official(?: Channel| Artist Channel)?|公式チャンネル|【公式】)\s*$", re.I)
_TRAIL_FEAT = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+([^()\[\]（）【】]+)", re.I)
_PRODUCER = re.compile(r"(?:[-‐\s・]|(?<=[a-z0-9぀-ヿ一-鿿]))[PＰ]$")
_SEPARATORS = (" - ", " – ", " — ", " / ", " ／ ", " | ", "｜", "／")


@dataclass
class ParsedTrack:
    title: str
    artists: list[str] = field(default_factory=list)
    producers: list[str] = field(default_factory=list)
    vocalists: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


def _key(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text or "")).strip().lower()


def is_noise(text: str) -> bool:
    k = re.sub(r"[\s_]+", " ", _key(text)).strip(" .:-")
    if not k:
        return True
    if k in NOISE_WORDS:
        return True
    words = [w for w in re.split(r"[\s/・,]+", k) if w]
    return bool(words) and all(w.strip(".") in NOISE_WORDS or re.fullmatch(r"\d{3,4}p?|ver\.?|version", w) for w in words)


def is_vocalist(name: str) -> bool:
    return _key(name) in VOCALISTS


def is_producer(name: str) -> bool:
    return bool(_PRODUCER.search((name or "").strip()))


def _space(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip(" \t-–—|/")


def clean_artist(name: str) -> str:
    out = _TOPIC.sub("", name or "")
    out = _CHANNEL_SUFFIX.sub("", out) if re.search(r"\s(?:VEVO|Official)", out, re.I) or "公式" in out else out
    return _space(out)


def clean_artists(raw: str | list[str] | None) -> list[str]:
    items = [raw] if isinstance(raw, str) else list(raw or [])
    seen: dict[str, str] = {}
    for item in items:
        for part in split_credit(clean_artist(item)):
            name = clean_artist(part)
            if name and _key(name) not in seen:
                seen[_key(name)] = name
    return list(seen.values())


def split_roles(names: list[str]) -> tuple[list[str], list[str], list[str]]:
    prod = [n for n in names if is_producer(n) and not is_vocalist(n)]
    voc = [n for n in names if is_vocalist(n)]
    other = [n for n in names if n not in prod and n not in voc]
    return prod, voc, other


def _take_brackets(title: str, out: ParsedTrack) -> str:
    def handle(match: re.Match) -> str:
        inner = next(g for g in match.groups() if g is not None)
        feat = _FEAT_IN.match(inner)
        if feat:
            out.artists += clean_artists(feat.group(1))
            return " "
        parts = [p for p in re.split(r"[/・、,&×]+|\s+x\s+", inner) if p.strip()]
        if parts and all(is_vocalist(p) for p in parts):
            out.vocalists += [p.strip() for p in parts]
            return " "
        if is_noise(inner):
            out.removed.append(inner.strip())
            return " "
        return match.group(0)

    title = _BRACKETS.sub(handle, title)
    def handle_paren(match: re.Match) -> str:
        inner = next(g for g in match.groups() if g is not None)
        feat = _FEAT_IN.match(inner)
        if feat:
            out.artists += clean_artists(feat.group(1))
            return " "
        if is_noise(inner) and inner.strip():
            out.removed.append(inner.strip())
            return " "
        return match.group(0)

    return _PAREN.sub(handle_paren, title)


def _split_title_credit(title: str, channel: str | None) -> tuple[str, str | None]:
    ch = _key(clean_artist(channel or ""))
    for sep in _SEPARATORS:
        if sep not in title:
            continue
        left, right = (s.strip() for s in title.split(sep, 1))
        if not left or not right:
            continue
        if ch and (ch == _key(left) or ch in [_key(a) for a in split_credit(left)]):
            return right, left
        if ch and (ch == _key(right) or ch in [_key(a) for a in split_credit(right)]):
            return left, right

        def credit_like(side: str) -> bool:
            names = split_credit(side)
            return bool(_TRAIL_FEAT.search(side)) or (bool(names) and any(is_producer(n) or is_vocalist(n) for n in names))

        if credit_like(right) and not credit_like(left):
            return left, right
        if credit_like(left) and not credit_like(right):
            return right, left
    return title, None


def parse_title(raw_title: str, channel: str | None = None) -> ParsedTrack:
    out = ParsedTrack(title="")
    title = _take_brackets(unicodedata.normalize("NFC", raw_title or ""), out)
    title = _space(title)
    title, credit = _split_title_credit(title, channel)
    trail = _TRAIL_FEAT.search(title)
    if trail:
        out.artists += clean_artists(trail.group(1))
        title = title[: trail.start()] + " " + title[trail.end():]
    if credit:
        out.artists = clean_artists(credit) + out.artists
    elif channel:
        out.artists = clean_artists(channel) + out.artists
    out.title = _space(title) or _space(raw_title)
    out.artists = clean_artists(out.artists)
    out.producers, voc, _ = split_roles(out.artists)
    out.vocalists = list(dict.fromkeys(out.vocalists + voc))
    out.vocalists = [v for v in out.vocalists]
    return out


def clean_title(raw_title: str, channel: str | None = None) -> str:
    return parse_title(raw_title, channel).title
