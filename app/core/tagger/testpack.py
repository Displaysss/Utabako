from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from app.core.models import LyricsDoc
from app.core.tagger import embed
from app.core.tagger.common import Picture, TagBundle, TagError
from app.core.tagger.files import handler_for

ALBUM = "Utabako Test Album"


@dataclass
class Variant:
    num: int
    ext: str
    fmt: str
    title: str
    artist: str
    album: str
    album_artist: str | None
    track_no: int | None = None
    track_total: int | None = None
    cover: bool = True
    artist_picture: bool = True
    group: str = ""
    purpose: str = ""
    look_for: str = ""

    @property
    def filename(self) -> str:
        return f"{self.num:02d} {self.group} {self.fmt}.{self.ext}".replace("  ", " ")


def variants() -> list[Variant]:
    v = []

    def add(**kw):
        v.append(Variant(num=len(v) + 1, **kw))

    for fmt, what in (("compatible", "LRC text with timestamps in the lyrics tag, plus SYLT"),
                      ("standard", "plain text in the lyrics tag, plus SYLT"),
                      ("plain", "plain text in the lyrics tag, no SYLT")):
        add(ext="mp3", fmt=fmt, title=f"Utabako {len(v) + 1:02d} {fmt}", artist="TAK", album=f"Utabako Test {len(v) + 1:02d}",
            album_artist="TAK", group="A-format", purpose=f"MP3, {what}",
            look_for="Are lyrics shown? Do the lines follow the music (highlight or scroll)? Do you see [00:12.34] stamps as text?")
    add(ext="mp3", fmt="compatible", title="Utabako 04 no artist picture", artist="TAK", album="Utabako Test 04", album_artist="TAK",
        artist_picture=False, group="B-pictures", purpose="Cover only, no artist picture",
        look_for="Cover shown (blue)? Compare with files 01 to 03: does the artist page look different without the red picture?")
    add(ext="mp3", fmt="compatible", title="Utabako 05 album part 1", artist="TAK", album=ALBUM, album_artist="TAK", track_no=1,
        track_total=2, group="B-album", purpose="Album with two tracks, album artist TAK, track artist TAK",
        look_for="Are files 05 and 06 shown as ONE album with 2 tracks, in order 1, 2?")
    add(ext="mp3", fmt="compatible", title="Utabako 06 album part 2", artist="TAK, DORIDORI", album=ALBUM, album_artist="TAK",
        track_no=2, track_total=2, group="B-album", purpose="Same album, track artist is 'TAK, DORIDORI'",
        look_for="Same album as 05 (not split in two)? Is the artist 'TAK, DORIDORI' listed under TAK, or as a separate artist?")
    for ext in ("m4a", "flac"):
        add(ext=ext, fmt="compatible", title=f"Utabako {len(v) + 1:02d} {ext}", artist="TAK", album=f"Utabako Test {len(v) + 1:02d}",
            album_artist="TAK", group="C-container", purpose=f"{ext.upper()}, LRC text in the lyrics tag"
            + (" (no SYLT, no artist picture in M4A)" if ext == "m4a" else " (no SYLT)"),
            look_for="Plays? Cover shown? Lyrics shown and following the music?")
    return v


@dataclass
class PackFile:
    variant: Variant
    path: Path
    ok: bool
    problem: str = ""


Runner = Callable[[list[str]], None]


def _default_run(args: list[str]) -> None:
    done = subprocess.run(args, capture_output=True, text=True)
    if done.returncode != 0:
        raise TagError(f"ffmpeg failed: {(done.stderr or '').strip().splitlines()[-1:] or done.returncode}")


def _base_audio(out: Path, ext: str, source: Path | None, seconds: float | None, duration: float, ffmpeg: str, run: Runner) -> None:
    args = [ffmpeg, "-y", "-loglevel", "error"]
    if source:
        args += ["-i", str(source)]
        if seconds:
            args += ["-t", f"{seconds:g}"]
    else:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration:g}"]
    args += ["-vn", "-map_metadata", "-1"]
    if ext == "mp3":
        if source and source.suffix.lower() == ".mp3":
            args += ["-c:a", "copy", "-id3v2_version", "3"]
        else:
            args += ["-c:a", "libmp3lame", "-q:a", "3", "-id3v2_version", "3"]
    elif ext == "m4a":
        args += ["-c:a", "aac", "-b:a", "128k"]
    else:
        args += ["-c:a", "flac"]
    run(args + [str(out)])


def _picture(path: Path, colour: str, ffmpeg: str, run: Runner) -> Picture:
    run([ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c={colour}:s=600x600", "-frames:v", "1", str(path)])
    return Picture.from_bytes(path.read_bytes())


def build_pack(out_dir: str | Path, doc: LyricsDoc, *, mode: str = "jp_romaji", source: str | Path | None = None,
               seconds: float | None = None, cover: str | Path | None = None, artist_picture: str | Path | None = None,
               year: int = 2025, ffmpeg: str | None = None, run: Runner | None = None) -> list[PackFile]:
    ffmpeg = ffmpeg or shutil.which("ffmpeg") or "ffmpeg"
    run = run or _default_run
    out = Path(out_dir)
    src = Path(source) if source else None
    if src and not src.is_file():
        raise TagError(f"audio file not found: {src}")
    for label, p in (("cover", cover), ("artist picture", artist_picture)):
        if p and not Path(p).is_file():
            raise TagError(f"{label} image not found: {p}")
    if not any(l.t is not None for l in doc.lines):
        raise TagError("this lyrics document has no timestamps; the test needs a synced one (lyrics ... --json FILE)")
    out.mkdir(parents=True, exist_ok=True)
    last = max((l.t or 0) for l in doc.lines)
    work = out / "_work"
    work.mkdir(exist_ok=True)
    try:
        pics = {
            "cover": Picture.from_bytes(Path(cover).read_bytes()) if cover else _picture(work / "cover.jpg", "0x2255cc", ffmpeg, run),
            "artist": Picture.from_bytes(Path(artist_picture).read_bytes()) if artist_picture
            else _picture(work / "artist.jpg", "0xcc2233", ffmpeg, run),
        }
        base: dict[str, Path] = {}
        result: list[PackFile] = []
        for v in variants():
            if v.ext not in base:
                base[v.ext] = work / f"base.{v.ext}"
                _base_audio(base[v.ext], v.ext, src, seconds, max(last + 5, 30), ffmpeg, run)
            path = out / v.filename
            shutil.copyfile(base[v.ext], path)
            h = handler_for(str(path))
            payload = embed.build_payload(doc, mode, v.fmt)
            bundle = TagBundle(title=v.title, artist=v.artist, album_artist=v.album_artist, album=v.album, track_no=v.track_no,
                               track_total=v.track_total, year=year, cover=pics["cover"] if v.cover else None,
                               artist_picture=pics["artist"] if v.artist_picture and h.artist_picture else None,
                               lyrics=payload.text, lyrics_lang=payload.lang,
                               synced=(payload.synced or []) if h.synced_lyrics else None)
            problem = ""
            try:
                h.write(path, bundle)
                got = h.read(path)
                if got.title != v.title or got.lyrics != payload.text:
                    problem = "tags read back differently from what was written"
                elif v.cover and not got.cover:
                    problem = "cover missing after writing"
                elif h.synced_lyrics and bool(got.synced) != bool(payload.synced):
                    problem = "synced lyrics not as expected"
            except TagError as exc:
                problem = str(exc)
            result.append(PackFile(v, path, not problem, problem))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    (out / "CHECKLIST.md").write_text(checklist(result, mode, bool(src)), encoding="utf-8", newline="\n")
    (out / "pack.json").write_text(json.dumps([{**asdict(f.variant), "file": f.path.name, "ok": f.ok, "problem": f.problem}
                                               for f in result], ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def checklist(files: list[PackFile], mode: str, real_audio: bool) -> str:
    lines = [
        "# Tuneo test: checklist",
        "",
        "1. Copy every audio file in this folder to your iPhone (Files app) and import them into Tuneo.",
        "2. Play each file for at least 20 seconds. Fill in the answers below, then paste this whole list back into the chat.",
        "3. Write `?` where you could not tell. Short answers are fine.",
        "",
        f"Lyrics mode in the files: {mode}. Blue image = the cover, red image = the artist picture."
        + ("" if real_audio else " The audio is a plain tone: you can tell whether lyrics appear and move over time, not whether they match a song."),
        "",
        "Answer codes: L = lyrics shown (none / text / text with [00:12.34] stamps visible / scrolling in sync),",
        "C = cover (none / blue / other), A = artist picture (none / red / blue), G = grouping (as described).",
        "",
    ]
    for f in files:
        v = f.variant
        lines += [f"## {f.path.name}", f"- What it is: {v.purpose}", f"- Look at: {v.look_for}"]
        lines.append("- Answer: L = ___   C = ___" + ("   A = ___" if v.group.startswith(("A", "B-p")) or v.ext == "flac" else "")
                     + ("   G = ___" if v.group == "B-album" else ""))
        if not f.ok:
            lines.append(f"- **Problem while making this file: {f.problem}**")
        lines.append("")
    lines += ["## Overall", "- Which file shows the lyrics best (number): ___",
              "- Does Tuneo have its own lyrics screen? Where? ___",
              "- Anything odd (wrong characters, duplicate songs, missing tracks): ___", ""]
    return "\n".join(lines)
