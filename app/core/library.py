from __future__ import annotations

import json
import os
from pathlib import Path

from app.core.lyrics.base import TrackQuery
from app.core.tagger import txt
from app.core.tagger.files import handler_for

EXTENSIONS = (".mp3", ".m4a", ".flac")
FILTERS = (("all", "All"), ("synced", "Synced"), ("unsynced", "Text only"), ("none", "No lyrics"), ("review", "Needs review"))
BADGES = {"synced": "Synced", "lrc": "Synced", "plain": "Text only", "none": "No lyrics"}
_COLS = ("path", "video_id", "title", "artist", "album", "lyrics_state", "mtime")


def rows(cache, query: str = "", state: str = "all") -> list[dict]:
    with cache._lock:
        found = cache._db.execute(f"SELECT {','.join(_COLS)} FROM library").fetchall()
    wanted = {"synced": ("synced", "lrc"), "unsynced": ("plain",), "none": ("none",)}.get(state)
    q = query.strip().casefold()
    flagged = {os.path.normcase(j["path"]) for _i, j in _flagged(cache)}
    out = [dict(zip(_COLS, r)) for r in found]
    for r in out:
        r["review"] = os.path.normcase(r["path"]) in flagged
    out = [r for r in out if (state != "review" or r["review"]) and (wanted is None or r["lyrics_state"] in wanted)
           and q in " ".join(r[k] or "" for k in ("title", "artist", "album")).casefold()]
    return sorted(out, key=lambda r: ((r["artist"] or "").casefold(), (r["title"] or "").casefold()))


def _flagged(cache) -> list[tuple[int, dict]]:
    with cache._lock:
        found = cache._db.execute("SELECT id, result_json FROM jobs WHERE result_json IS NOT NULL").fetchall()
    out = []
    for job_id, text in found:
        try:
            result = json.loads(text)
            if result.get("path") and (result.get("sync") or {}).get("needs_review"):
                out.append((job_id, result))
        except (ValueError, AttributeError):
            continue
    return out


def mark_reviewed(cache, path: str) -> None:
    for job_id, result in _flagged(cache):
        if os.path.normcase(result["path"]) == os.path.normcase(path):
            result["sync"]["needs_review"] = False
            with cache._lock:
                cache._db.execute("UPDATE jobs SET result_json=? WHERE id=?", (json.dumps(result), job_id))
                cache._db.commit()


def _store(cache, path: str, tags, mtime: float) -> None:
    with cache._lock:
        cache._db.execute(
            "INSERT INTO library(path,title,artist,album,lyrics_state,mtime) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET title=excluded.title, artist=excluded.artist, album=excluded.album, "
            "lyrics_state=excluded.lyrics_state, mtime=excluded.mtime",
            (path, tags.title or Path(path).stem, tags.artist, tags.album, tags.lyrics_state, mtime))
        cache._db.commit()


def rescan(cache, folder: str | Path) -> dict:
    folder = Path(folder)
    result = {"read": 0, "removed": 0, "failed": 0, "missing_folder": not folder.is_dir()}
    if result["missing_folder"]:
        return result
    known = {r["path"]: r["mtime"] for r in rows(cache)}
    seen = set()
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            if not name.lower().endswith(EXTENSIONS):
                continue
            path = str(Path(root) / name)
            try:
                mtime = os.path.getmtime(path)
                seen.add(path)
                if known.get(path) != mtime:
                    _store(cache, path, handler_for(path).read(path), mtime)
                    result["read"] += 1
            except Exception:
                result["failed"] += 1
    gone = [(p,) for p in known if p not in seen]
    with cache._lock:
        cache._db.executemany("DELETE FROM library WHERE path=?", gone)
        cache._db.commit()
    result["removed"] = len(gone)
    return result


def refetch(svc, cache, path: str, output_dir: str | Path) -> str:
    from app.core.pipeline import lyrics_bundle

    handler = handler_for(path)
    tags = handler.read(path)
    if not tags.title or not tags.artist:
        return "The file needs a title and an artist tag to search for lyrics."
    if svc.resolver is None:
        return "Lyrics search is not available."
    found = svc.resolver.resolve(TrackQuery(titles=[tags.title], artists=[tags.artist], album=tags.album,
                                            duration=tags.duration), use_cache=False)
    if not found.found:
        return "No lyrics found. The file was not changed."
    doc = found.doc
    if not doc.synced and tags.lyrics_state in ("synced", "lrc"):
        return "Only plain text was found. Your timed lyrics were kept."
    mode, notes = svc.settings.lyrics_mode, []
    bundle = lyrics_bundle(doc, handler, svc.settings, mode, svc.settings.embed_format, notes)
    if bundle is None:
        return f"{notes[-1]}. The file was not changed."
    handler.write(path, bundle)
    _store(cache, path, handler.read(path), os.path.getmtime(path))
    try:
        txt.write_txt(output_dir, doc, mode, title=tags.title, artist=tags.artist, album=tags.album)
    except Exception as exc:
        return f"Lyrics updated, but the .txt could not be written: {exc}"
    return f"Lyrics updated from {doc.source}" + ("." if doc.synced else " (no timestamps).")
