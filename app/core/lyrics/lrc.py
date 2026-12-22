from __future__ import annotations

import re
from dataclasses import dataclass, replace

from app.core.models import LyricLine, LyricsDoc

_TIME = r"(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?"
_TS = re.compile(r"\[" + _TIME + r"\]")
_LEAD = re.compile(r"^(?:\s*\[" + _TIME + r"\])+")
_TAG = re.compile(r"^\s*\[([A-Za-z]{2,8}):(.*)\]\s*$")
_WORD_TS = re.compile(r"<" + _TIME + r">")
KNOWN_TAGS = {"ar", "ti", "al", "au", "by", "offset", "length", "re", "ve", "la", "tool"}
TAG_ORDER = ("ti", "ar", "al", "au", "by", "la", "length")

MODES = ("jp", "romaji", "jp_romaji", "en", "both")


def _seconds(minutes: str, seconds: str, fraction: str | None) -> float:
    frac = int(fraction) / 10 ** len(fraction) if fraction else 0.0
    return int(minutes) * 60 + int(seconds) + frac


def format_timestamp(t: float) -> str:
    cs = max(0, round(t * 100))
    minutes, rest = divmod(cs, 6000)
    secs, hundredths = divmod(rest, 100)
    return f"{minutes:02d}:{secs:02d}.{hundredths:02d}"


def parse_lrc(text: str, source: str = "", language: str | None = None) -> LyricsDoc:
    text = (text or "").lstrip("\ufeff")
    tags: dict[str, str] = {}
    timed: list[tuple[float, str]] = []
    plain: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        m = _TAG.match(line)
        if m and m.group(1).lower() in KNOWN_TAGS:
            tags[m.group(1).lower()] = m.group(2).strip()
            continue
        lead = _LEAD.match(line)
        if lead:
            stamps = [_seconds(*g) for g in _TS.findall(line[: lead.end()])]
            body = _WORD_TS.sub("", line[lead.end():])
            body = re.sub(r"\s{2,}", " ", body).strip()
            timed.extend((t, body) for t in stamps)
        else:
            plain.append(line.strip())

    if timed:
        offset_ms = 0.0
        try:
            offset_ms = float(tags.pop("offset", 0) or 0)
        except ValueError:
            tags.pop("offset", None)
        timed = [(max(0.0, t - offset_ms / 1000), body) for t, body in timed]
        timed.sort(key=lambda x: x[0])
        lines = [LyricLine(t, body) for t, body in timed]
        return LyricsDoc(lines=lines, synced=True, source=source, language=language, tags=tags)

    tags.pop("offset", None)
    while plain and not plain[0]:
        plain.pop(0)
    while plain and not plain[-1]:
        plain.pop()
    lines, previous_blank = [], False
    for p in plain:
        if not p and previous_blank:
            continue
        lines.append(LyricLine(None, p))
        previous_blank = not p
    return LyricsDoc(lines=lines, synced=False, source=source, language=language, tags=tags)


@dataclass(frozen=True)
class RenderedLine:
    t: float | None
    text: str
    kind: str


@dataclass
class Rendered:
    lines: list[RenderedLine]
    mode: str
    effective_mode: str
    synced: bool
    note: str = ""


def available_modes(doc: LyricsDoc) -> list[str]:
    modes = ["jp"]
    if doc.has_romaji:
        modes += ["romaji", "jp_romaji"]
    if doc.has_translation:
        modes.append("en")
    if doc.has_romaji or doc.has_translation:
        modes.append("both")
    return modes


_SECTION_WORDS = (
    r"verse|chorus|pre[\s-]?chorus|post[\s-]?chorus|pre[\s-]?refrain|refrain|bridge|intro|outro|interlude|hook|"
    r"instrumental|instrument|break|solo|drop|coda|ending|tag|rap|spoken|narration|speech|final chorus|last chorus|"
    r"double chorus|guitar solo|"
    r"[A-Da-d]メロ|サビ|大サビ|落ちサビ|ラスサビ|ラストサビ|間奏|イントロ|アウトロ|ブリッジ|ソロ|[0-9１-９]番|[Aa]-?melo"
)
_NUM = r"(?:\s*[0-9０-９]+)?"
_REPEAT = r"(?:\s*[x×X]\s*\d+)?"
_SECTION = re.compile(
    r"^\s*(?:"
    r"[\[\(（【\{［]\s*(?:" + _SECTION_WORDS + r")" + _NUM + _REPEAT + r"\s*(?:[:：\-–,]\s*[^\]\)）】\}］]*)?[\]\)）】\}］]"
    r"|(?:" + _SECTION_WORDS + r")" + _NUM + r"\s*[:：]"
    r")\s*$",
    re.IGNORECASE,
)


def is_section_marker(text: str | None) -> bool:
    return bool(text) and bool(_SECTION.match(text))


def strip_sections(doc: LyricsDoc) -> LyricsDoc:
    if not any(is_section_marker(l.text) for l in doc.lines):
        return doc
    out: list = []
    for line in doc.lines:
        if is_section_marker(line.text):
            continue
        if not line.text and (not out or not out[-1].text):
            continue
        out.append(line)
    while out and not out[-1].text:
        out.pop()
    return replace(doc, lines=out)


def _same(a: str | None, b: str | None) -> bool:
    return (a or "").strip().casefold() == (b or "").strip().casefold()


def render(doc: LyricsDoc, mode: str = "jp_romaji") -> Rendered:
    if mode not in MODES:
        raise ValueError(f"unknown lyrics mode: {mode}")
    doc = strip_sections(doc)
    effective, note = mode, ""
    if mode in ("romaji", "jp_romaji") and not doc.has_romaji:
        effective, note = "jp", "no romaji available; showing original text"
    elif mode == "en" and not doc.has_translation:
        effective, note = "jp", "no translation available; showing original text"
    elif mode == "both" and not (doc.has_romaji or doc.has_translation):
        effective, note = "jp", "no romaji or translation available; showing original text"

    out: list[RenderedLine] = []
    for line in doc.lines:
        orig = RenderedLine(line.t, line.text, "original")
        rom = RenderedLine(line.t, line.romaji, "romaji") if line.romaji and not _same(line.romaji, line.text) else None
        tr = RenderedLine(line.t, line.translation, "translation") if line.translation and not _same(line.translation, line.text) else None
        if effective == "jp":
            out.append(orig)
        elif effective == "romaji":
            out.append(rom or orig)
        elif effective == "jp_romaji":
            out.extend([orig] + ([rom] if rom else []))
        elif effective == "en":
            out.append(tr or orig)
        else:
            out.extend([orig] + [x for x in (rom, tr) if x])
    return Rendered(out, mode, effective, doc.synced, note)


def to_lrc(rendered: Rendered, tags: dict | None = None) -> str:
    out: list[str] = []
    for key in TAG_ORDER:
        if tags and tags.get(key):
            out.append(f"[{key}:{tags[key]}]")
    for ln in rendered.lines:
        out.append(f"[{format_timestamp(ln.t)}]{ln.text}" if ln.t is not None else ln.text)
    return "\n".join(out) + "\n"


def to_plain(rendered: Rendered) -> str:
    return "\n".join(ln.text for ln in rendered.lines) + "\n"


def doc_to_lrc(doc: LyricsDoc, mode: str = "jp_romaji", with_tags: bool = True) -> str:
    return to_lrc(render(doc, mode), doc.tags if with_tags else None)


def shifted(doc: LyricsDoc, delta: float, start: int = 0, end: int | None = None) -> LyricsDoc:
    lines = []
    for i, ln in enumerate(doc.lines):
        if ln.t is not None and i >= start and (end is None or i < end):
            ln = replace(ln, t=max(0.0, ln.t + delta))
        lines.append(ln)
    return replace(doc, lines=lines)
