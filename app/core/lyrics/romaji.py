from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import replace
from typing import Protocol

from app.core.models import LyricLine, LyricsDoc

log = logging.getLogger(__name__)

_JAPANESE = re.compile(r"[぀-ヿ㐀-䶿一-鿿ｦ-ﾟ]")
_KANJI_WITH_READING = re.compile(r"([㐀-䶿一-鿿々]+)[（(]([぀-ヿ・ー]+)[）)]")
_PARTICLES = {"は": "wa", "へ": "e", "を": "o"}
_ATTACH_LEFT = re.compile(r"^[\s,.;:!?)\]}»”’…、。！？）」』】]+$")
_ATTACH_RIGHT = re.compile(r"^[(\[{«“‘（「『【]+$")


_PUNCT = str.maketrans({"、": ",", "。": ".", "「": '"', "」": '"', "『": '"', "』": '"', "・": " ", "〜": "~"})


class Reader(Protocol):
    def convert(self, text: str) -> str: ...


class RomajiUnavailable(RuntimeError):
    pass


def has_japanese(text: str) -> bool:
    return bool(_JAPANESE.search(text or ""))


_STYLIZED_KATAKANA = re.compile(r"(?<=[\u3400-\u4dbf\u4e00-\u9fff々])[\u30a1-\u30f6]+")


def _to_hiragana(match: re.Match) -> str:
    return "".join(chr(ord(c) - 0x60) for c in match.group(0))


_PRONOUN_ROMAJI = {"君": "kimi", "僕": "boku", "俺": "ore", "私": "watashi"}


def prepare(text: str) -> str:
    text = _KANJI_WITH_READING.sub(r"\2", text or "")
    return _STYLIZED_KATAKANA.sub(_to_hiragana, text)


def join_items(items) -> str:
    out = ""
    prev_open = True
    for it in items:
        orig = it.get("orig", "")
        rom = _PARTICLES.get(orig) or _PRONOUN_ROMAJI.get(orig) or it.get("hepburn") or orig
        rom = unicodedata.normalize("NFKC", rom.translate(_PUNCT)).strip()
        if not rom:
            continue
        if not out or prev_open or _ATTACH_LEFT.match(rom):
            out += rom
        else:
            out += " " + rom
        prev_open = bool(_ATTACH_RIGHT.match(rom))
    return re.sub(r"\s+", " ", out).strip()


class KakasiReader:

    def __init__(self, kakasi=None) -> None:
        if kakasi is None:
            try:
                import pykakasi
            except ImportError as exc:
                raise RomajiUnavailable("pykakasi is not installed (pip install pykakasi)") from exc
            kakasi = pykakasi.kakasi()
        self._kakasi = kakasi

    def convert(self, text: str) -> str:
        return join_items(self._kakasi.convert(prepare(text)))


def available() -> bool:
    try:
        import pykakasi
    except ImportError:
        return False
    return True


def fill_romaji(doc: LyricsDoc, reader: Reader, overwrite: bool = False) -> tuple[LyricsDoc, int]:
    lines, filled = [], 0
    for line in doc.lines:
        if line.text and has_japanese(line.text) and (overwrite or not line.romaji):
            try:
                rom = reader.convert(line.text).strip()
            except Exception as exc:
                log.warning("romaji failed for %r: %s", line.text, exc)
                rom = ""
            if rom and rom != line.text:
                lines.append(replace(line, romaji=rom))
                filled += 1
                continue
        lines.append(replace(line))
    return replace(doc, lines=lines), filled
