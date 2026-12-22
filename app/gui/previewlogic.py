from __future__ import annotations

from app.core import picture_edits, pipeline
from app.core.http import HttpClient
from app.core.meta import art, enrich, links, resolve, ytm
from app.core.models import TrackMeta

FIELDS = (("title", "Title"), ("artists", "Artists (separate with commas)"), ("album", "Album"), ("year", "Year"))


def is_video(text: str) -> bool:
    return links.parse_link(text).kind == "video"


def run_preview(text: str, prefer_topic: bool, backend=None) -> dict:
    res = resolve.resolve_video(backend or ytm.RealBackend(), links.parse_link(text).video_id, prefer_topic=prefer_topic)
    meta = pipeline.finalize_meta(res.final, [])
    return {"video_id": meta.video_id, "badge": res.badge, "title": meta.title, "artists": meta.artist_line,
            "album": meta.album or "", "year": str(meta.year or ""),
            "duration": meta.duration, "cover_url": meta.cover_url or ""}


def album_options(candidates) -> list[dict]:
    groups: dict[str, list] = {}
    for c in candidates:
        if c.name and c.lists_song:
            groups.setdefault(enrich.album_key(c.name), []).append(c)
    out = []
    for group in groups.values():
        years = [c.year for c in group if c.year]
        numbered = next((c for c in group if c.track_no), None)
        out.append({"name": group[0].name, "year": str(min(years)) if years else "",
                    "kind": "compilation" if any(c.kind == "compilation" for c in group) else group[0].kind,
                    "track_no": numbered.track_no if numbered else None,
                    "track_total": numbered.track_total if numbered else None})
    return sorted(out, key=lambda o: (o["kind"] == "compilation", o["year"] or "9999"))


def run_albums(info: dict, title: str, artists: str, settings) -> list[dict]:
    meta = TrackMeta(title.strip(), [a.strip() for a in artists.split(",") if a.strip()], album=info["album"] or None,
                     year=int(info["year"]) if info["year"] else None, duration=info.get("duration"), video_id=info["video_id"])
    http = HttpClient.from_settings(settings, None)
    try:
        return album_options(enrich.enrich(meta, http).candidates)
    finally:
        http.close()


def run_pictures(kind: str, info: dict, title: str, artists: str, settings) -> list[tuple]:
    meta = TrackMeta(title.strip(), [a.strip() for a in artists.split(",") if a.strip()], album=info["album"] or None,
                     duration=info.get("duration"), video_id=info["video_id"], cover_url=info.get("cover_url") or None,
                     source_kind=info["badge"].lower())
    http = HttpClient.from_settings(settings, None)
    try:
        report = enrich.enrich(meta, http)
        cands = (art.artist_candidates(meta, report.artist_pictures) if kind == "artist"
                 else art.cover_candidates(meta, report.candidates, report.choice))
        found = []
        for c in cands[:8]:
            try:
                found.append((c.source, c.url, picture_edits.read(c.url, http)))
            except Exception:
                continue
        return found
    finally:
        http.close()


def edits(before: dict, after: dict) -> dict:
    out: dict = {}
    for key, _label in FIELDS:
        value = after.get(key, "").strip()
        if not value or value == before.get(key, ""):
            continue
        if key == "artists":
            out[key] = [a.strip() for a in value.split(",") if a.strip()]
        elif key == "year":
            if not (value.isdigit() and len(value) == 4):
                raise ValueError("The year needs four digits.")
            out[key] = int(value)
        else:
            out[key] = value
    return out
