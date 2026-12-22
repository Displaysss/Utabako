from __future__ import annotations

from app.core.meta import ytm

SEEDS = 4
MAX_ROWS = 20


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


def fetch(seeds: list[str], owned: set[str], client=None) -> list[dict]:
    if client is None:
        from ytmusicapi import YTMusic

        client = YTMusic()
    radios, failure = [], None
    for seed in seeds:
        try:
            radios.append(client.get_watch_playlist(videoId=seed, radio=True, limit=25).get("tracks") or [])
        except Exception as exc:
            failure = exc
    if not radios and failure is not None:
        raise ytm.YtmError(str(failure))
    return mix(owned, radios)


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
    tracks = client.get_playlist(value, limit=50).get("tracks") or []
    return [entry("song", t.get("title") or "?", t["videoId"],
                  ", ".join(a["name"] for a in t.get("artists") or [] if a.get("name")))
            for t in tracks if t.get("videoId")]
