from __future__ import annotations

import io
from pathlib import Path

from app.core.meta import art


def crop_box(width: int, height: int, zoom: float, x: float, y: float) -> tuple[int, int, int, int]:
    side = max(1, round(min(width, height) / max(1.0, zoom)))
    left, top = round((width - side) * x), round((height - side) * y)
    return left, top, left + side, top + side


def read(src: str, http) -> bytes:
    data = art._download(http, None, src) if src.startswith(("http://", "https://")) else Path(src).read_bytes()
    if not data:
        raise art.ArtError("the chosen picture could not be loaded")
    return data


def make(data: bytes, crop, max_px: int, quality: int, src: str = ""):
    Image, ImageOps = art._pil()
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGBA")
    flat = Image.new("RGB", img.size, (255, 255, 255))
    flat.paste(img, mask=img.getchannel("A"))
    out = io.BytesIO()
    flat.crop(crop_box(*flat.size, *crop)).save(out, "PNG")
    return art.process_image(out.getvalue(), max_px=max_px, quality=quality, source="chosen", url=src)


def apply(res, o: dict, http, settings, warnings: list[str]):
    for key, attr, px in (("cover", "cover", settings.cover_max_px), ("artist", "artist", settings.artist_picture_max_px)):
        choice = (o.get("pictures") or {}).get(key)
        if not choice:
            continue
        try:
            image = make(read(choice["src"], http), choice["crop"], px, settings.cover_jpeg_quality, choice["src"])
        except Exception as exc:
            warnings.append(f"your {key} picture was not used: {exc}")
            continue
        res = res if res is not None else art.ArtResult()
        setattr(res, attr, image)
    return res
