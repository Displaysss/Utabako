from __future__ import annotations

import re
import urllib.request

from PySide6.QtCore import QRect
from PySide6.QtGui import QImage, QPixmap

from app.core import paths

_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def video_id(value: str) -> str | None:
    found = re.search(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})", value)
    return found.group(1) if found else value if _ID.match(value) else None


def square(data: bytes) -> QImage:
    image = QImage.fromData(data)
    side = min(image.width(), image.height())
    return image.copy(QRect((image.width() - side) // 2, (image.height() - side) // 2, side, side)) if side else image


def fetch(vid: str) -> QImage:
    cached = paths.data_dir() / "thumbs" / f"{vid}.jpg"
    if cached.is_file():
        return square(cached.read_bytes())
    with urllib.request.urlopen(f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg", timeout=10) as reply:
        data = reply.read(1_000_000)
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(data)
    return square(data)


def load_into(card, value: str, tasks) -> None:
    vid = video_id(value)
    if vid is None:
        return

    def done(image: QImage) -> None:
        if image.isNull():
            return
        try:
            card.set_artwork(QPixmap.fromImage(image))
        except RuntimeError:
            pass

    tasks.submit(lambda: fetch(vid), done, lambda _exc: None)
