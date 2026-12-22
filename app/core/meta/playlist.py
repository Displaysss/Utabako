from __future__ import annotations

from app.core.meta import links


def is_list(text: str) -> bool:
    return links.parse_link(text).kind in ("playlist", "album")


def expand(text: str, client=None) -> tuple[str, list[str]]:
    link = links.parse_link(text)
    if link.kind == "playlist" and (link.is_mix or link.needs_login):
        raise ValueError("Mixes, Liked videos and Watch later cannot be imported.")
    if link.kind not in ("playlist", "album"):
        raise ValueError("This is not a playlist or album link.")
    if client is None:
        from ytmusicapi import YTMusic

        client = YTMusic()
    data = (client.get_album(link.browse_id) if link.kind == "album"
            else client.get_playlist(link.playlist_id, limit=None))
    ids = dict.fromkeys(t.get("videoId") for t in data.get("tracks") or [])
    songs = [f"https://music.youtube.com/watch?v={v}" for v in ids if v]
    if not songs:
        raise ValueError("The list has no songs that can be downloaded (private or empty).")
    return data.get("title") or "Playlist", songs
