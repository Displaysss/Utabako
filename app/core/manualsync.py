from __future__ import annotations

from app.core.tagger import txt
from app.core.tagger.files import handler_for


def save(settings, path: str, doc, mode: str, output_dir) -> str:
    from app.core.pipeline import lyrics_bundle

    handler = handler_for(path)
    tags = handler.read(path)
    fmt = settings.embed_format
    if fmt == "plain":
        fmt = "compatible"
    notes: list[str] = []
    bundle = lyrics_bundle(doc, handler, settings, mode, fmt, notes)
    if bundle is None:
        return f"{notes[-1]}. Nothing was changed."
    handler.write(path, bundle)
    try:
        txt.write_txt(output_dir, doc, mode, title=tags.title, artist=tags.artist, album=tags.album)
    except Exception as exc:
        return f"Timing saved in the song, but the .txt could not be written: {exc}"
    return "Timing saved."
