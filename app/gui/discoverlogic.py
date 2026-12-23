from __future__ import annotations

import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from app.core.meta import ytm

SEEDS = 8
ARTISTS = 4
MAX_ROWS = 240


def mix(owned: set[str], radios: list[list[dict]]) -> list[dict]:
    seen: dict[str, dict] = {}
    for tracks in radios:
        for position, t in enumerate(tracks):
            vid = t.get("videoId")
            if not vid or vid in owned:
                continue
            row = seen.setdefault(vid, {"video_id": vid, "title": t.get("title") or "?", "seeds": 0, "position": position,
                                        "artist": ", ".join(a["name"] for a in t.get("artists") or [] if a.get("name"))})
            row["seeds"] += 1
            row["position"] = min(row["position"], position)
    return sorted(seen.values(), key=lambda r: (-r["seeds"], r["position"]))[:MAX_ROWS]


def _client():
    from ytmusicapi import YTMusic

    return YTMusic()


def _song(t: dict) -> dict:
    return entry("song", t.get("title") or "?", t["videoId"],
                 ", ".join(a["name"] for a in t.get("artists") or [] if a.get("name")))


def shelves(history: list[dict], client=None, rng=random) -> list[tuple[str, list[dict]]]:
    used = {h["video_id"] for h in history}
    seeds = rng.sample(history, min(SEEDS, len(history)))
    if not seeds:
        return []
    artists = [name for name, _n in Counter(h["artist"] for h in history if h.get("artist")).most_common(ARTISTS)]
    failures: list[Exception] = []

    def radio(video_id: str, limit: int) -> list[dict]:
        try:
            yt = client or _client()
            return yt.get_watch_playlist(videoId=video_id, radio=True, limit=limit).get("tracks") or []
        except Exception as exc:
            failures.append(exc)
            return []

    def by_artist(name: str) -> list[dict]:
        try:
            return (client or _client()).search(name, filter="songs", limit=60) or []
        except Exception as exc:
            failures.append(exc)
            return []

    with ThreadPoolExecutor(max_workers=4) as pool:
        first = pool.submit(radio, seeds[0]["video_id"], 120)
        rest = [pool.submit(radio, s["video_id"], 50) for s in seeds[1:]]
        more = [pool.submit(by_artist, name) for name in artists]
    because = mix(used, [first.result()])
    mixed = mix(used, [job.result() for job in rest])
    found = [job.result() for job in more]
    producers = mix(used, found)

    def fresh(rows: list[dict]) -> list[dict]:
        out = []
        for r in rows:
            if r["video_id"] not in used:
                used.add(r["video_id"])
                out.append(entry("song", r["title"], r["video_id"], r["artist"]))
        return out

    name = seeds[0].get("title")
    result = [(f"Because you downloaded {name}" if name else "Because of a recent download", fresh(because)),
              ("More from producers you like", fresh(producers)),
              ("Mixed from your downloads", fresh(mixed))]
    result = [(title, rows) for title, rows in result if rows]
    if not result and failures:
        raise ytm.YtmError(str(failures[0]))
    return result


COUNTRIES = (("ZZ", "Global"), ("US", "United States"), ("JP", "Japan"), ("MX", "Mexico"), ("KR", "South Korea"),
             ("GB", "United Kingdom"))


def entry(kind: str, title: str, value: str, detail: str = "") -> dict:
    return {"kind": kind, "title": title, "value": value, "detail": detail}


def browse(kind: str, value: str, client=None) -> list[dict]:
    if client is None:
        from ytmusicapi import YTMusic

        client = YTMusic()
    if kind == "charts":
        data = client.get_charts(value)
        lists = []
        for key in ("videos", "genres"):
            group = data.get(key)
            lists += group if isinstance(group, list) else []
        return [entry("playlist", p["title"], p["playlistId"]) for p in lists if p.get("playlistId")]
    if kind == "moods":
        return [entry("category", c["title"], c["params"], section)
                for section, items in client.get_mood_categories().items() for c in items]
    if kind == "category":
        return [entry("playlist", p["title"], p["playlistId"], p.get("description") or "")
                for p in client.get_mood_playlists(value) if p.get("playlistId")]
    tracks = client.get_playlist(value, limit=200).get("tracks") or []
    return [_song(t) for t in tracks if t.get("videoId")]
