from __future__ import annotations

FORMATS = ("mp3", "m4a")
DEFAULT_FORMAT = "mp3"
MP3_QUALITY = "320"
MP3_QUALITIES = ("320", "192", "128")


def _norm(audio_format: str | None) -> str:
    fmt = (audio_format or DEFAULT_FORMAT).strip().lower()
    if fmt in ("mp4", "aac"):
        fmt = "m4a"
    return fmt if fmt in FORMATS else DEFAULT_FORMAT


def download_options(audio_format: str | None = None, quality: str | None = None) -> dict:
    fmt = _norm(audio_format)
    if fmt == "m4a":
        selector = "bestaudio[ext=m4a]/bestaudio/best"
        post = {"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}
    else:
        selector = "bestaudio/best"
        post = {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": quality if quality in MP3_QUALITIES else MP3_QUALITY}
    return {"format": selector, "postprocessors": [post], "noplaylist": True, "quiet": True}


def output_extension(audio_format: str | None = None) -> str:
    return _norm(audio_format)
