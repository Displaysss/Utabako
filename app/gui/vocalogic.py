from __future__ import annotations

from app.core.http import HttpClient
from app.gui.discoverlogic import entry

BASE = "https://vocadb.net/api/"
COMMON = {"fields": "Artists,PVs", "lang": "Default", "languagePreference": "Default"}


def song(item: dict) -> dict:
    pvs = [p for p in item.get("pvs") or [] if p.get("service") == "Youtube" and not p.get("disabled") and p.get("url")]
    pvs.sort(key=lambda p: p.get("pvType") != "Original")
    credits = item.get("artists") or []
    artist = item.get("artistString") or ""
    producers = [c.get("name", "") for c in credits if "Producer" in str(c.get("categories", ""))]
    vocals = [c.get("name", "") for c in credits if "Vocalist" in str(c.get("categories", ""))]
    title = item.get("name") or item.get("defaultName") or "?"
    detail = " · ".join(p for p in (", ".join(producers), ", ".join(vocals)) if p) or artist
    value = pvs[0]["url"] if pvs else f"{producers[0] if producers else artist} - {title}"
    return entry("input", title, value, detail)


def browse(kind: str, value: str, http) -> list[dict]:
    if kind == "home":
        return [entry("popular", "Popular songs", ""), entry("new", "New this month", "", "Highest rated of the last 30 days")]
    if kind == "find":
        data = http.get_json(BASE + "artists", params={"query": value, "maxResults": 10, "sort": "FollowerCount",
                                                       "nameMatchMode": "Auto", "lang": "Default"}) or {}
        return [entry("artist", a["name"], str(a["id"]), a.get("artistType", "")) for a in data.get("items") or []]
    if kind == "new":
        data = http.get_json(BASE + "songs/top-rated",
                             params={"durationHours": 720, "filterBy": "PublishDate", "maxResults": 30, **COMMON}) or []
        return [song(s) for s in data]
    params = {"sort": "RatingScore", "songTypes": "Original", "maxResults": 30, **COMMON}
    if kind == "artist":
        params["artistId[]"] = value
    return [song(s) for s in (http.get_json(BASE + "songs", params=params) or {}).get("items") or []]


def run(kind: str, value: str, settings) -> list[dict]:
    http = HttpClient.from_settings(settings, None)
    try:
        return browse(kind, value, http)
    finally:
        http.close()
