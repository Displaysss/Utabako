from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from urllib.parse import parse_qs, unquote, urlsplit

VIDEO_ID = re.compile(r"[\w-]{11}")
_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be",
          "youtube-nocookie.com", "www.youtube-nocookie.com", "gaming.youtube.com"}
_LOOKS_LIKE_URL = re.compile(r"^(?:https?://)?(?:[\w-]+\.)+[a-z]{2,}(?::\d+)?(?:[/?#]|$)", re.I)
_URL_IN_TEXT = re.compile(r"(?:https?://|(?<![\w.@-])(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)/)[^\s<>\"'）」】]+", re.I)
_BARE_PLAYLIST = re.compile(r"^(?:PL|UU|FL|VL|OLAK5uy_|RDCLAK5uy_)[\w-]{10,}$")
_BARE_VIDEO = re.compile(r"^[\w-]{11}$")
_VIDEO_PATHS = {"shorts": "short", "embed": "embed", "live": "live", "v": "embed", "e": "embed"}
_PRIVATE_LISTS = {"LL": "Liked videos", "WL": "Watch later", "LM": "Liked music"}


@dataclass
class ParsedLink:

    kind: str
    raw: str = ""
    video_id: str | None = None
    playlist_id: str | None = None
    browse_id: str | None = None
    channel: str | None = None
    text: str | None = None
    music: bool = False
    source: str = ""
    start: int | None = None
    is_album: bool = False
    is_mix: bool = False
    needs_login: bool = False
    reason: str = ""

    @property
    def is_link(self) -> bool:
        return self.kind not in ("text",)

    @property
    def has_playlist(self) -> bool:
        return self.kind == "video" and bool(self.playlist_id) and not self.is_mix and not self.needs_login

    @property
    def watch_url(self) -> str | None:
        if not self.video_id:
            return None
        return f"https://music.youtube.com/watch?v={self.video_id}" if self.music else f"https://www.youtube.com/watch?v={self.video_id}"

    @property
    def playlist_url(self) -> str | None:
        if not self.playlist_id:
            return None
        host = "music.youtube.com" if self.music else "www.youtube.com"
        return f"https://{host}/playlist?list={self.playlist_id}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["watch_url"], d["playlist_url"] = self.watch_url, self.playlist_url
        return d


def _looks_like_video_id(text: str) -> bool:
    if not _BARE_VIDEO.fullmatch(text):
        return False
    if re.search(r"[\d_-]", text):
        return True
    return bool(re.search(r"[a-z]", text) and re.search(r"[A-Z]", text[1:]))


def parse_start(value: str | None) -> int | None:
    if not value:
        return None
    value = value.strip().lower()
    if value.isdigit():
        return int(value)
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?", value)
    if m and any(m.groups()):
        h, mi, s = (int(g or 0) for g in m.groups())
        return h * 3600 + mi * 60 + s
    return None


def _playlist_flags(pid: str) -> dict:
    return {
        "is_album": pid.startswith("OLAK5uy_"),
        "is_mix": pid.startswith("RD") and not pid.startswith("RDCLAK5uy_"),
        "needs_login": pid in _PRIVATE_LISTS,
    }


def _first(query: dict, key: str) -> str | None:
    values = query.get(key)
    return values[0].strip() if values and values[0].strip() else None


def _video(raw, vid, *, music, source, query, playlist=None) -> ParsedLink:
    if not vid or not VIDEO_ID.fullmatch(vid):
        return ParsedLink("unsupported", raw, music=music, source=source, reason=f"'{vid or ''}' is not a video id (11 characters)")
    link = ParsedLink("video", raw, video_id=vid, music=music, source=source,
                      start=parse_start(_first(query, "t") or _first(query, "start")))
    if playlist and (re.fullmatch(r"[\w-]{10,}", playlist) or playlist in _PRIVATE_LISTS):
        link.playlist_id = playlist
        for k, v in _playlist_flags(playlist).items():
            setattr(link, k, v)
    return link


def parse_link(text: str) -> ParsedLink:
    raw = (text or "").strip()
    if not raw:
        return ParsedLink("text", raw, text="", source="text")
    if not _LOOKS_LIKE_URL.match(raw) or " " in raw:
        if _looks_like_video_id(raw):
            return ParsedLink("video", raw, video_id=raw, source="id")
        if _BARE_PLAYLIST.fullmatch(raw):
            return ParsedLink("playlist", raw, playlist_id=raw, source="id", **_playlist_flags(raw))
        return ParsedLink("text", raw, text=raw, source="text")
    url = raw if re.match(r"https?://", raw, re.I) else "https://" + raw
    try:
        parts = urlsplit(url)
    except ValueError:
        return ParsedLink("unsupported", raw, reason="not a valid link")
    host = (parts.hostname or "").lower()
    if host not in _HOSTS:
        return ParsedLink("unsupported", raw, reason=f"{host or 'this'} is not a YouTube link")
    music = host == "music.youtube.com"
    query = parse_qs(parts.query)
    if parts.fragment and "t=" in parts.fragment:
        query.setdefault("t", [parts.fragment.split("t=", 1)[1].split("&")[0]])
    segs = [unquote(s) for s in parts.path.split("/") if s]
    playlist = _first(query, "list")

    if host in ("youtu.be", "www.youtu.be"):
        return _video(raw, segs[0] if segs else None, music=False, source="youtu.be", query=query, playlist=playlist)
    if not segs or segs[0] == "watch":
        vid = _first(query, "v")
        if vid:
            return _video(raw, vid, music=music, source="watch", query=query, playlist=playlist)
        if playlist:
            return ParsedLink("playlist", raw, playlist_id=playlist, music=music, source="playlist", **_playlist_flags(playlist))
        return ParsedLink("unsupported", raw, music=music, reason="no video or playlist in this link")
    head = segs[0]
    if head in _VIDEO_PATHS and len(segs) > 1:
        return _video(raw, segs[1], music=music, source=_VIDEO_PATHS[head], query=query, playlist=playlist)
    if head == "playlist":
        if playlist:
            return ParsedLink("playlist", raw, playlist_id=playlist, music=music, source="playlist", **_playlist_flags(playlist))
        return ParsedLink("unsupported", raw, music=music, reason="a playlist link without a list id")
    if head == "browse" and len(segs) > 1:
        if segs[1].startswith("MPREb_"):
            return ParsedLink("album", raw, browse_id=segs[1], music=music, source="browse")
        if segs[1].startswith(("UC", "MPLA")):
            return ParsedLink("channel", raw, channel=segs[1], music=music, source="browse")
        if segs[1].startswith("VL") and len(segs[1]) > 4:
            pid = segs[1][2:]
            return ParsedLink("playlist", raw, playlist_id=pid, music=music, source="browse", **_playlist_flags(pid))
        return ParsedLink("unsupported", raw, music=music, reason="this music.youtube.com page is not a song, album or playlist")
    if head in ("channel", "c", "user") and len(segs) > 1:
        return ParsedLink("channel", raw, channel=segs[1], music=music, source="channel")
    if head.startswith("@"):
        return ParsedLink("channel", raw, channel=head, music=music, source="channel")
    return ParsedLink("unsupported", raw, music=music, reason="this YouTube page is not a video, playlist, album or channel")


def parse_many(text: str) -> list[ParsedLink]:
    out: list[ParsedLink] = []
    seen: set[tuple] = set()
    for line in (text or "").replace("\r", "\n").split("\n"):
        line = line.strip()
        if not line:
            continue
        urls = _URL_IN_TEXT.findall(line)
        items = [u.rstrip(".,;:!?)]}") for u in urls] if urls else [line]
        for item in items:
            link = parse_link(item)
            key = (link.kind, link.video_id, link.playlist_id, link.browse_id, link.channel, (link.text or "").casefold())
            if key not in seen:
                seen.add(key)
                out.append(link)
    return out
