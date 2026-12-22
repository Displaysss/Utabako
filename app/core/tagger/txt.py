from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.core.lyrics import lrc
from app.core.models import LyricsDoc
from app.core.tagger.common import TagError

LYRICS_SUBDIR = "lyrics"
MAX_STEM = 150

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


@dataclass
class TxtResult:
    text: str
    note: str = ""


def safe_name(text: str) -> str:
    out = _BAD.sub("_", text or "")
    out = re.sub(r"\s+", " ", out).strip().rstrip(". ")
    return out


def txt_filename(artist: str | None, title: str | None) -> str:
    a, t = safe_name(artist or ""), safe_name(title or "")
    stem = f"{a} - {t}" if a and t else (t or a or "lyrics")
    stem = stem[:MAX_STEM].rstrip(". ")
    if stem.split(".")[0].upper() in _RESERVED:
        stem = "_" + stem
    return (stem or "lyrics") + ".txt"


def lyrics_dir(output_dir: str | Path) -> Path:
    return Path(output_dir) / LYRICS_SUBDIR


def build_txt(doc: LyricsDoc, mode: str = "jp_romaji", *, title: str | None = None, artist: str | None = None,
              album: str | None = None, header: bool = True) -> TxtResult:
    rendered = lrc.render(doc, mode)
    notes = [rendered.note] if rendered.note else []
    timed = rendered.synced and any(l.t is not None for l in rendered.lines)
    if not timed:
        notes.append("lyrics have no timestamps: .txt is plain text")
        return TxtResult(lrc.to_plain(rendered).rstrip("\n") + "\n", "; ".join(notes))
    tags = {k: v for k, v in (doc.tags or {}).items() if k in ("ti", "ar", "al")} if header else {}
    if header:
        for key, value in (("ti", title), ("ar", artist), ("al", album)):
            if value:
                tags[key] = value
    return TxtResult(lrc.to_lrc(rendered, tags or None), "; ".join(notes))


def write_txt(output_dir: str | Path, doc: LyricsDoc, mode: str = "jp_romaji", *, title: str | None = None,
              artist: str | None = None, album: str | None = None, header: bool = True,
              folder: str | Path | None = None) -> tuple[Path, TxtResult]:
    result = build_txt(doc, mode, title=title, artist=artist, album=album, header=header)
    target_dir = Path(folder) if folder else lyrics_dir(output_dir)
    path = target_dir / txt_filename(artist, title)
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target_dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(result.text)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as exc:
        raise TagError(f"cannot write {path}: {exc}") from exc
    return path, result
