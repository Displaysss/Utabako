from __future__ import annotations

import gc

from app.gui.profile import memory_mb


def yt_dlp():
    from yt_dlp import YoutubeDL

    ydl = YoutubeDL({"quiet": True})
    ydl.get_info_extractor("Youtube")
    return ydl


def ytmusic():
    from ytmusicapi import YTMusic

    return YTMusic()


def romaji():
    import pykakasi

    reader = pykakasi.kakasi()
    reader.convert("今すぐ輪廻")
    return reader


def pipeline():
    import app.core.pipeline as module

    return module


def main() -> int:
    kept, last = [], 0
    for name, load in (("start", None), ("pipeline code", pipeline), ("yt-dlp", yt_dlp), ("YouTube Music", ytmusic), ("romaji", romaji)):
        try:
            if load:
                kept.append(load())
        except Exception as exc:
            print(f"{name:16} failed: {exc}")
            continue
        mem = memory_mb()
        now = mem[0] if mem else 0
        print(f"{name:16} {now:4} MB  (+{now - last})")
        last = now
    kept.clear()
    gc.collect()
    mem = memory_mb()
    print(f"{'after release':16} {mem[0] if mem else 0:4} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
