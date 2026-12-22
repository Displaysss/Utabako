from __future__ import annotations

import os
from pathlib import Path

from app.core import library
from app.core.tagger import txt
from app.core.tagger.common import TagBundle
from app.core.tagger.files import handler_for


def load(paths: list[str]) -> tuple[list[tuple[str, TagBundle]], list[str]]:
    items, errors = [], []
    for path in paths:
        try:
            items.append((path, handler_for(path).read(path)))
        except Exception as exc:
            errors.append(f"{Path(path).name}: {exc}")
    return items, errors


def clean(changes: dict) -> dict:
    return {k: v.strip() for k, v in changes.items() if v and v.strip()}


def preview(items, changes: dict) -> list[tuple[str, str, list[str]]]:
    new = clean(changes)
    groups: dict[tuple[str, str], list[str]] = {}
    for path, t in items:
        album = new.get("album", t.album) or "(no album)"
        owner = new.get("album_artist", t.album_artist) or new.get("artist", t.artist) or "(no artist)"
        groups.setdefault((album, owner), []).append(t.title or Path(path).stem)
    return [(a, o, titles) for (a, o), titles in sorted(groups.items())]


def _move_txt(output_dir, old: TagBundle, new: TagBundle) -> None:
    folder = txt.lyrics_dir(output_dir)
    source = folder / txt.txt_filename(old.artist, old.title)
    target = folder / txt.txt_filename(new.artist, new.title)
    if source != target and source.is_file() and not target.exists():
        source.rename(target)


def apply(cache, items, changes: dict, output_dir) -> str:
    new = clean(changes)
    if not new:
        return "Nothing to change."
    done, errors = 0, []
    for path, old in items:
        try:
            handler = handler_for(path)
            handler.write(path, TagBundle(**new))
            tags = handler.read(path)
            library._store(cache, path, tags, os.path.getmtime(path))
            done += 1
            if "artist" in new:
                _move_txt(output_dir, old, tags)
        except Exception as exc:
            errors.append(f"{Path(path).name}: {exc}")
    text = f"Updated {done} of {len(items)} files."
    return text + (" Problems: " + "; ".join(errors[:3]) if errors else "")
