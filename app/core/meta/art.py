from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from app.core.http import HttpClient, HttpError
from app.core.meta import enrich as en
from app.core.models import TrackMeta

log = logging.getLogger(__name__)

MIN_COVER_PX = 300
ITUNES_PX = 1200
VOCADB_ARTIST_PICTURE = "https://vocadb.net/Artist/Picture/{}"
COVER_ART_ARCHIVE = "https://coverartarchive.org/release/{}/front-1200"
MAX_TRIES_PER_SOURCE = 3
CACHE_LIMIT_BYTES = 300 * 1024 * 1024
SOURCE_LABELS = {"ytm": "YouTube Music", "itunes": "iTunes", "coverartarchive": "Cover Art Archive", "vocadb": "VocaDB", "video": "video frame"}


class ArtError(Exception):
    pass


@dataclass
class ArtCandidate:
    kind: str
    source: str
    url: str
    label: str = ""
    square: bool = True


@dataclass
class ArtImage:
    data: bytes
    mime: str
    width: int
    height: int
    source: str
    url: str
    original: tuple[int, int] = (0, 0)
    note: str = ""

    def to_picture(self):
        from app.core.tagger.common import Picture

        return Picture(self.data, self.mime)

    @property
    def low_resolution(self) -> bool:
        return min(self.width, self.height) < MIN_COVER_PX


@dataclass
class ArtResult:
    cover: ArtImage | None = None
    artist: ArtImage | None = None
    candidates: list[ArtCandidate] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def is_video_frame(url: str) -> bool:
    return host_of(url) in ("i.ytimg.com", "img.youtube.com", "i9.ytimg.com") or host_of(url).endswith(".ytimg.com")


def is_google_image(url: str) -> bool:
    h = host_of(url)
    return h.endswith("googleusercontent.com") or h.endswith("ggpht.com")


_GOOGLE_SIZE = re.compile(r"=w\d+-h\d+(?:-[A-Za-z0-9-]+)?$")


def raise_google_size(url: str, px: int = 1200) -> str:
    return _GOOGLE_SIZE.sub(f"=w{px}-h{px}-l90-rj", url) if is_google_image(url) else url


def itunes_size(url: str, px: int = ITUNES_PX) -> str:
    return re.sub(r"/\d+x\d+(bb|cc)?(?=\.\w+$)", f"/{px}x{px}bb", url) if "mzstatic.com" in host_of(url) else url


def cover_candidates(meta: TrackMeta, candidates: list[en.AlbumCandidate] | None = None, choice: en.AlbumChoice | None = None) -> list[ArtCandidate]:
    out: list[ArtCandidate] = []
    seen: set[str] = set()

    def add(source: str, url: str | None, label: str = "", square: bool = True) -> None:
        if url and url not in seen:
            seen.add(url)
            out.append(ArtCandidate("cover", source, url, label, square))

    chosen = choice.album if choice and choice.album else None
    chosen_key = en.album_key(choice.name) if choice and choice.name and not choice.fallback else (en.album_key(meta.album) if meta.album else "")
    name = (choice.name if choice else None) or meta.album or ""
    ytm_art_ok = choice is None or (chosen is not None and chosen.source == "ytm")
    if meta.cover_url and is_google_image(meta.cover_url) and ytm_art_ok:
        add("ytm", raise_google_size(meta.cover_url), name)
    same = [c for c in (candidates or []) if chosen_key and en.album_key(c.name) == chosen_key]
    for c in same:
        if c.source == "itunes":
            add("itunes", itunes_size(c.cover_url) if c.cover_url else None, c.name)
    mb = [c for c in same if c.source == "musicbrainz" and c.ref]
    for c in mb[:MAX_TRIES_PER_SOURCE]:
        add("coverartarchive", COVER_ART_ARCHIVE.format(c.ref), c.name)
    for c in same:
        if c.source == "vocadb":
            add("vocadb", c.cover_url, c.name)
    if meta.cover_url and is_video_frame(meta.cover_url):
        add("video", meta.cover_url, "video frame", square=False)
    return out


def _fold(text: str) -> str:
    return en._loose(text)


def artist_candidates(meta: TrackMeta, pictures: list[dict] | None) -> list[ArtCandidate]:
    wanted = {_fold(a) for a in meta.artists + meta.producers if a}

    def names(p: dict) -> set[str]:
        return {_fold(p["name"]), *(_fold(x) for x in p.get("aliases") or [])}

    pics = [p for p in pictures or [] if p.get("category") == "producer" or names(p) & wanted]
    pics = [p for p in pics if p.get("category") != "vocalist" or names(p) & wanted]
    pics.sort(key=lambda p: 0 if names(p) & wanted else 1)
    return [ArtCandidate("artist", "vocadb", VOCADB_ARTIST_PICTURE.format(p["id"]), p["name"]) for p in pics]


def _pil():
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise ArtError("Pillow is not installed: pip install Pillow") from exc
    return Image, ImageOps


def trim_bars(img, threshold: int = 14):
    gray = img.convert("L").point(lambda v: 255 if v > threshold else 0)
    box = gray.getbbox()
    if not box:
        return img
    l, t, r, b = box
    w, h = img.size
    if (r - l) * (b - t) >= 0.5 * w * h and (r - l < w * 0.98 or b - t < h * 0.98):
        return img.crop(box)
    return img


def process_image(data: bytes, max_px: int = 1000, quality: int = 90, square: bool = False, source: str = "", url: str = "") -> ArtImage:
    Image, ImageOps = _pil()
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as exc:
        raise ArtError(f"not a readable image ({type(exc).__name__})") from exc
    original = img.size
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        base = Image.new("RGB", rgba.size, (255, 255, 255))
        base.paste(rgba, mask=rgba.getchannel("A"))
        img = base
    else:
        img = img.convert("RGB")
    notes = []
    if square:
        trimmed = trim_bars(img)
        if trimmed.size != img.size:
            notes.append("black bars removed")
        img = trimmed
        w, h = img.size
        if w != h:
            side = min(w, h)
            left, top = (w - side) // 2, (h - side) // 2
            img = img.crop((left, top, left + side, top + side))
            notes.append("cropped to a square")
    if max(img.size) > max_px:
        img.thumbnail((max_px, max_px), Image.LANCZOS)
        notes.append(f"scaled to {img.size[0]}x{img.size[1]}")
    out = io.BytesIO()
    img.save(out, "JPEG", quality=int(quality), optimize=True)
    return ArtImage(out.getvalue(), "image/jpeg", img.size[0], img.size[1], source, url, original, ", ".join(notes))


class ArtStore:

    def __init__(self, folder: str | Path, limit: int = CACHE_LIMIT_BYTES, now=time.time) -> None:
        self.folder, self.limit, self._now = Path(folder), limit, now
        self.folder.mkdir(parents=True, exist_ok=True)

    def _path(self, url: str) -> Path:
        return self.folder / (hashlib.sha1(url.encode("utf-8")).hexdigest() + ".img")

    def get(self, url: str) -> bytes | None:
        path = self._path(url)
        try:
            data = path.read_bytes()
            os.utime(path, (self._now(), self._now()))
            return data
        except OSError:
            return None

    def put(self, url: str, data: bytes) -> None:
        path = self._path(url)
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, path)
        except OSError as exc:
            log.warning("cannot cache image %s: %s", url, exc)

    def size(self) -> int:
        return sum(f.stat().st_size for f in self.folder.glob("*.img"))

    def prune(self) -> int:
        files = sorted(self.folder.glob("*.img"), key=lambda f: f.stat().st_mtime)
        total, removed = sum(f.stat().st_size for f in files), 0
        for f in files:
            if total <= self.limit:
                break
            total -= f.stat().st_size
            f.unlink(missing_ok=True)
            removed += 1
        return removed

    def clear(self) -> int:
        n = 0
        for f in self.folder.glob("*.img"):
            f.unlink(missing_ok=True)
            n += 1
        return n


def _download(http: HttpClient, store: ArtStore | None, url: str) -> bytes | None:
    if store is not None:
        hit = store.get(url)
        if hit is not None:
            return hit
    data = http.get_bytes(url, none_on_404=True)
    if data and store is not None:
        store.put(url, data)
    return data or None


def pick_image(cands: list[ArtCandidate], http: HttpClient, store: ArtStore | None, *, max_px: int, quality: int, square_crop: bool,
               notes: list[str], min_px: int = MIN_COVER_PX) -> ArtImage | None:
    spare: ArtImage | None = None
    for c in cands:
        label = SOURCE_LABELS.get(c.source, c.source)
        try:
            data = _download(http, store, c.url)
            if data is None:
                notes.append(f"{label}: no picture (404)")
                continue
            img = process_image(data, max_px, quality, square=square_crop and not c.square, source=c.source, url=c.url)
        except (HttpError, ArtError) as exc:
            notes.append(f"{label}: {exc}")
            continue
        if min(img.width, img.height) < min_px:
            notes.append(f"{label}: only {img.width}x{img.height}, kept as a spare")
            spare = spare or img
            continue
        notes.append(f"{label}: {img.original[0]}x{img.original[1]} used" + (f" ({img.note})" if img.note else ""))
        return img
    if spare is not None:
        notes.append(f"nothing better than {spare.width}x{spare.height} from {SOURCE_LABELS.get(spare.source, spare.source)}: used it")
    return spare


def fetch_art(meta: TrackMeta, http: HttpClient, report: en.EnrichReport | None = None, store: ArtStore | None = None, *,
              want_artist: bool = False, cover_px: int = 1000, artist_px: int = 500, quality: int = 90, square_crop: bool = True) -> ArtResult:
    res = ArtResult()
    cands = cover_candidates(meta, report.candidates if report else None, report.choice if report else None)
    res.candidates = list(cands)
    res.cover = pick_image(cands, http, store, max_px=cover_px, quality=quality, square_crop=square_crop, notes=res.notes)
    if res.cover:
        meta.cover_url = res.cover.url
    else:
        res.notes.append("no cover found")
    if want_artist:
        acands = artist_candidates(meta, report.artist_pictures if report else None)
        res.candidates += acands
        if not acands:
            res.notes.append("artist picture: VocaDB knows no picture for the credited artists")
        else:
            res.artist = pick_image(acands, http, store, max_px=artist_px, quality=quality, square_crop=False, notes=res.notes, min_px=100)
            if res.artist:
                meta.artist_image_url = res.artist.url
    if store is not None:
        store.prune()
    return res
