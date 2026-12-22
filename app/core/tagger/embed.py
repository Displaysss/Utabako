from __future__ import annotations

from dataclasses import dataclass

from app.core.lyrics import lrc
from app.core.models import LyricsDoc
from app.core.tagger.common import EMBED_FORMATS

_LANG = {"ja": "jpn", "en": "eng", "ko": "kor", "zh": "zho", "es": "spa", "fr": "fra", "de": "deu"}


@dataclass
class LyricsPayload:
    text: str
    synced: list[tuple[str, int]] | None
    lang: str
    note: str = ""


def lang_code(language: str | None) -> str:
    return _LANG.get((language or "").lower()[:2], "und")


def build_payload(doc: LyricsDoc, mode: str = "jp_romaji", fmt: str = "compatible") -> LyricsPayload:
    if fmt not in EMBED_FORMATS:
        raise ValueError(f"unknown embed format: {fmt} (use {', '.join(EMBED_FORMATS)})")
    rendered = lrc.render(doc, mode)
    timed = rendered.synced and any(l.t is not None for l in rendered.lines)
    notes = [rendered.note] if rendered.note else []
    if not timed:
        if fmt != "plain":
            notes.append("lyrics have no timestamps: written as plain text, no SYLT")
        return LyricsPayload(lrc.to_plain(rendered).rstrip("\n"), None, lang_code(doc.language), "; ".join(notes))
    if fmt == "compatible":
        text = lrc.to_lrc(rendered).rstrip("\n")
    else:
        text = lrc.to_plain(rendered).rstrip("\n")
    sylt = None
    if fmt != "plain":
        sylt = [(l.text, max(0, round(l.t * 1000))) for l in rendered.lines if l.t is not None and l.text]
    return LyricsPayload(text, sylt, lang_code(doc.language), "; ".join(notes))
