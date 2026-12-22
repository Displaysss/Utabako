from __future__ import annotations

from pathlib import Path

from app.core.tagger.common import Picture, TagBundle, TagError

ID3_VERSION = 3
COVER_FRONT = 3
COVER_ARTIST = 8
UTF16 = 1
SYLT_MILLISECONDS = 2
SYLT_LYRICS = 1


def _mutagen():
    try:
        from mutagen import id3
    except ImportError as exc:
        raise TagError("mutagen is not installed (pip install mutagen)") from exc
    return id3


def _load(id3, path: Path, create: bool):
    try:
        return id3.ID3(str(path))
    except id3.ID3NoHeaderError:
        if create:
            return id3.ID3()
        return None
    except FileNotFoundError:
        raise TagError(f"file not found: {path}") from None
    except Exception as exc:
        raise TagError(f"cannot read tags of {path}: {exc}") from exc


def _text(tags, frame_id: str):
    frames = tags.getall(frame_id)
    return str(frames[0].text[0]) if frames and frames[0].text else None


def _pictures(tags, kind: int):
    return [f for f in tags.getall("APIC") if f.type == kind]


def write_mp3(path: str | Path, bundle: TagBundle) -> None:
    id3 = _mutagen()
    path = Path(path)
    if not path.is_file():
        raise TagError(f"file not found: {path}")
    tags = _load(id3, path, create=True)

    def set_text(frame_id: str, cls, value):
        if value is None:
            return
        tags.delall(frame_id)
        if value != "":
            tags.add(cls(encoding=UTF16, text=[value]))

    set_text("TIT2", id3.TIT2, bundle.title)
    set_text("TPE1", id3.TPE1, bundle.artist)
    set_text("TPE2", id3.TPE2, bundle.album_artist)
    set_text("TALB", id3.TALB, bundle.album)
    if bundle.track_no is not None:
        tags.delall("TRCK")
        if bundle.track_no > 0:
            n = f"{bundle.track_no}/{bundle.track_total}" if bundle.track_total else str(bundle.track_no)
            tags.add(id3.TRCK(encoding=UTF16, text=[n]))
    if bundle.year is not None:
        tags.delall("TDRC")
        tags.delall("TYER")
        if bundle.year > 0:
            tags.add(id3.TDRC(encoding=UTF16, text=[str(bundle.year)]))

    for kind, pic, desc in ((COVER_FRONT, bundle.cover, "Cover"), (COVER_ARTIST, bundle.artist_picture, "Artist")):
        if pic is None:
            continue
        for frame in _pictures(tags, kind):
            tags.delall(frame.HashKey)
        if pic.data:
            tags.add(id3.APIC(encoding=UTF16, mime=pic.mime, type=kind, desc=desc, data=pic.data))

    if bundle.lyrics is not None:
        tags.delall("USLT")
        if bundle.lyrics:
            tags.add(id3.USLT(encoding=UTF16, lang=bundle.lyrics_lang, desc="", text=bundle.lyrics))
    if bundle.synced is not None:
        tags.delall("SYLT")
        if bundle.synced:
            tags.add(id3.SYLT(encoding=UTF16, lang=bundle.lyrics_lang, format=SYLT_MILLISECONDS, type=SYLT_LYRICS,
                              desc="", text=list(bundle.synced)))
    try:
        tags.save(str(path), v2_version=ID3_VERSION)
    except Exception as exc:
        raise TagError(f"cannot write tags to {path}: {exc}") from exc


def read_mp3(path: str | Path) -> TagBundle:
    id3 = _mutagen()
    path = Path(path)
    if not path.is_file():
        raise TagError(f"file not found: {path}")
    tags = _load(id3, path, create=False)
    out = TagBundle()
    try:
        from mutagen.mp3 import MP3

        out.duration = float(MP3(str(path)).info.length)
    except Exception:
        pass
    if tags is None:
        return out
    version = getattr(tags, "version", (2, ID3_VERSION, 0))
    out.container = f"ID3v{version[0]}.{version[1]}"
    out.title, out.artist = _text(tags, "TIT2"), _text(tags, "TPE1")
    out.album_artist, out.album = _text(tags, "TPE2"), _text(tags, "TALB")
    trck = _text(tags, "TRCK")
    if trck:
        no, _, total = trck.partition("/")
        out.track_no = int(no) if no.strip().isdigit() else None
        out.track_total = int(total) if total.strip().isdigit() else None
    year = _text(tags, "TDRC") or _text(tags, "TYER")
    if year and year[:4].isdigit():
        out.year = int(year[:4])
    for kind, attr in ((COVER_FRONT, "cover"), (COVER_ARTIST, "artist_picture")):
        found = _pictures(tags, kind)
        if found:
            setattr(out, attr, Picture(bytes(found[0].data), found[0].mime or Picture.sniff(bytes(found[0].data))))
    uslt = tags.getall("USLT")
    if uslt:
        out.lyrics, out.lyrics_lang = str(uslt[0].text), str(uslt[0].lang or "und")
    sylt = tags.getall("SYLT")
    if sylt:
        out.synced = [(str(t), int(ms)) for t, ms in sylt[0].text]
        if not uslt:
            out.lyrics_lang = str(sylt[0].lang or "und")
    return out
