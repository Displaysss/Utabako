from __future__ import annotations

import importlib.util
import logging
import os
import re
import shutil
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, ContextManager, Iterable

from app.core import download_options as dlopts
from app.core.events import EventBus, JobProgress

log = logging.getLogger(__name__)

WORK_DIR_NAME = ".utabako-work"
_FINALIZE_LOCK = threading.Lock()
FINALIZE_LOCK = _FINALIZE_LOCK
EXISTS_POLICIES = ("rename", "overwrite", "skip")


class DownloadError(Exception):

    def __init__(self, kind: str, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.detail = detail

    @property
    def retryable(self) -> bool:
        return self.kind in RETRYABLE_KINDS

    def to_dict(self) -> dict:
        return {"kind": self.kind, "message": self.message, "detail": self.detail, "retryable": self.retryable}


class DownloadCancelled(DownloadError):
    def __init__(self, message: str = "download cancelled") -> None:
        super().__init__("cancelled", message)


class _Stop(Exception):
    pass


RETRYABLE_KINDS = frozenset({"network", "rate_limit", "blocked"})

_ANSI = re.compile(r"\x1b\[[0-9;]*m")

_RULES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("ffmpeg", ("ffmpeg", "not found"), "ffmpeg was not found. Install it (Windows: winget install ffmpeg) and run `python run.py doctor`."),
    ("ffmpeg", ("ffprobe", "not found"), "ffmpeg was not found. Install it (Windows: winget install ffmpeg) and run `python run.py doctor`."),
    ("js_runtime", ("javascript runtime",), "yt-dlp needs a JavaScript runtime (Deno) to read YouTube. Install Deno, then update yt-dlp (pip install -U \"yt-dlp[default]\")."),
    ("js_runtime", ("challenge solving",), "yt-dlp could not solve YouTube's challenge. Install Deno and update yt-dlp (pip install -U \"yt-dlp[default]\")."),
    ("private", ("private video",), "This video is private."),
    ("age", ("confirm your age",), "This video is age-restricted and needs a signed-in account, which Utabako does not support."),
    ("age", ("age-restricted",), "This video is age-restricted and needs a signed-in account, which Utabako does not support."),
    ("region", ("available in your country",), "This video is not available in your country."),
    ("region", ("blocked it in your country",), "This video is blocked in your country."),
    ("bot_check", ("not a bot",), "YouTube asked for a sign-in check (\"not a bot\"). Update yt-dlp (pip install -U yt-dlp) and try again later."),
    ("upcoming", ("premieres in",), "This video has not been released yet (a premiere)."),
    ("upcoming", ("live event will begin",), "This is a live stream that has not started."),
    ("unavailable", ("video unavailable",), "This video is unavailable (removed, or not public)."),
    ("unavailable", ("has been removed",), "This video has been removed."),
    ("unavailable", ("account associated with this video has been terminated",), "This video was removed with its channel."),
    ("unavailable", ("this video is not available",), "This video is not available."),
    ("format", ("requested format is not available",), "YouTube sent no audio stream yt-dlp could use. Most often yt-dlp is out of date or has no JavaScript runtime: pip install -U \"yt-dlp[default]\" and install Deno (winget install DenoLand.Deno)."),
    ("rate_limit", ("http error 429",), "YouTube is limiting requests. Wait a few minutes and try again."),
    ("rate_limit", ("too many requests",), "YouTube is limiting requests. Wait a few minutes and try again."),
    ("blocked", ("http error 403",), "YouTube refused the download (403). Update yt-dlp (pip install -U yt-dlp) and try again."),
    ("disk", ("no space left",), "The disk is full."),
    ("disk", ("permission denied",), "Utabako may not write to that folder (permission denied)."),
    ("disk", ("errno 28",), "The disk is full."),
    ("network", ("getaddrinfo",), "No connection to YouTube (name lookup failed). Check the internet connection."),
    ("network", ("name resolution",), "No connection to YouTube (name lookup failed). Check the internet connection."),
    ("network", ("timed out",), "The connection to YouTube timed out. Try again."),
    ("network", ("unable to download",), "Could not reach YouTube. Check the internet connection and try again."),
    ("network", ("connection",), "The connection to YouTube broke. Try again."),
    ("network", ("http error 5",), "YouTube had a server problem. Try again later."),
    ("network", ("ssl",), "A secure connection to YouTube failed. Try again."),
    ("bad_input", ("unsupported url",), "That link is not something yt-dlp can download."),
    ("bad_input", ("is not a valid url",), "That is not a valid link."),
)


def classify_error(text: str) -> tuple[str, str]:
    clean = _ANSI.sub("", str(text or "")).strip()
    low = clean.lower()
    for kind, words, message in _RULES:
        if all(w in low for w in words):
            return kind, message
    first = clean.splitlines()[0] if clean else "download failed"
    first = re.sub(r"^ERROR:\s*", "", first)
    return "other", first[:300]


_BAD_CHARS = {"<": "＜", ">": "＞", ":": "：", '"': "＂", "/": "／", "\\": "＼", "|": "｜", "?": "？", "*": "＊"}
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def safe_filename(text: str, max_len: int = 150) -> str:
    out = "".join(_BAD_CHARS.get(ch, ch) for ch in str(text or ""))
    out = re.sub(r"\s+", " ", out)
    out = _CONTROL.sub("", out).strip()
    out = out[: max(1, max_len)].rstrip(" .")
    out = out.lstrip(" ")
    if not out:
        return "track"
    if out.split(".")[0].lower() in _RESERVED:
        out = "_" + out
    return out


def build_stem(artists: Iterable[str] | str | None, title: str | None, max_len: int = 150) -> str:
    if isinstance(artists, str):
        artists = [artists]
    credit = ", ".join(a.strip() for a in (artists or []) if a and a.strip())
    title = (title or "").strip()
    text = f"{credit} - {title}" if credit and title else credit or title
    return safe_filename(text, max_len)


def target_path(dest_dir: str | Path, stem: str | None, audio_format: str | None = None, fallback: str | None = None) -> Path:
    ext = dlopts.output_extension(audio_format)
    dest = Path(dest_dir)
    room = max(40, 240 - len(str(dest.resolve())) - len(ext) - 8)
    return dest / f"{safe_filename(stem or fallback or 'track', min(150, room))}.{ext}"


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for n in range(2, 10_000):
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not candidate.exists():
            return candidate
    raise DownloadError("disk", f"too many files named like {path.name}")


def source_url(source: str, allow_any_url: bool = False) -> tuple[str, str | None]:
    from app.core.meta import links

    text = (source or "").strip()
    link = links.parse_link(text)
    if link.kind == "video" and link.video_id:
        return f"https://www.youtube.com/watch?v={link.video_id}", link.video_id
    if allow_any_url and re.match(r"^https?://", text):
        return text, None
    reason = link.reason if link.kind == "unsupported" and link.reason else "not a video link or id"
    raise ValueError(f"cannot download {text[:80]!r}: {reason}")


@dataclass
class DownloadProgress:

    stage: str
    percent: float | None = None
    downloaded: int | None = None
    total: int | None = None
    speed: float | None = None
    eta: float | None = None
    message: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def format_progress(p: DownloadProgress) -> str:
    bits = [p.stage]
    if p.percent is not None:
        bits.append(f"{p.percent:5.1f}%")
    if p.speed:
        bits.append(f"{_size(p.speed)}/s")
    if p.eta is not None and p.stage == "downloading":
        eta = int(p.eta)
        bits.append(f"eta {eta // 60}:{eta % 60:02d}")
    if p.message:
        bits.append(p.message)
    return "  ".join(bits)


def _size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


class _Tracker:

    def __init__(self, on_progress, cancel: threading.Event | None, bus: EventBus | None, job_id: int | None, min_interval: float) -> None:
        self.on_progress, self.cancel, self.bus, self.job_id = on_progress, cancel, bus, job_id
        self.min_interval = min_interval
        self._last_emit = 0.0
        self._last_stage = ""
        self.last: DownloadProgress | None = None
        self.stream: dict = {}

    def check_cancel(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise _Stop()

    def emit(self, p: DownloadProgress, force: bool = False) -> None:
        now = time.monotonic()
        if not (force or p.stage != self._last_stage or now - self._last_emit >= self.min_interval):
            return
        self._last_emit, self._last_stage, self.last = now, p.stage, p
        if self.on_progress is not None:
            try:
                self.on_progress(p)
            except Exception:
                log.exception("progress callback failed")
        if self.bus is not None and self.job_id is not None:
            self.bus.publish(JobProgress(self.job_id, p.stage, float(p.percent or 0.0), p.message))

    def progress_hook(self, d: dict) -> None:
        self.check_cancel()
        status = d.get("status")
        if not self.stream and isinstance(d.get("info_dict"), dict):
            self.stream = {k: d["info_dict"].get(k) for k in ("acodec", "abr")}
        if status == "downloading":
            done = d.get("downloaded_bytes") or 0
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            pct = min(100.0, done / total * 100.0) if total else None
            self.emit(DownloadProgress("downloading", pct, done, total, d.get("speed"), d.get("eta")))
        elif status == "finished":
            size = d.get("downloaded_bytes") or d.get("total_bytes")
            self.emit(DownloadProgress("downloading", 100.0, size, size, None, 0), force=True)

    def postprocessor_hook(self, d: dict) -> None:
        self.check_cancel()
        if d.get("status") == "started":
            self.emit(DownloadProgress("converting", None, message="ffmpeg"))


class _YdlLogger:

    def debug(self, msg: str) -> None:
        log.debug("yt-dlp: %s", msg)

    def info(self, msg: str) -> None:
        log.debug("yt-dlp: %s", msg)

    def warning(self, msg: str) -> None:
        log.warning("yt-dlp: %s", msg)

    def error(self, msg: str) -> None:
        log.error("yt-dlp: %s", msg)


def ytdlp_version() -> str | None:
    try:
        spec = importlib.util.find_spec("yt_dlp")
        if spec is None or not spec.origin:
            return None
        text = Path(spec.origin).with_name("version.py").read_text(encoding="utf-8")
    except (OSError, ValueError, ImportError):
        return None
    found = re.search(r"^__version__\s*=\s*['\"]([^'\"]+)", text, re.MULTILINE)
    return found.group(1) if found else None


def _default_factory(options: dict) -> ContextManager[Any]:
    try:
        from yt_dlp import YoutubeDL
    except ImportError as exc:
        raise DownloadError("missing", "yt-dlp is not installed: pip install yt-dlp") from exc
    return YoutubeDL(options)


def build_options(audio_format: str | None, work_dir: Path, tracker: _Tracker | None = None, *, ffmpeg_location: str | None = None,
                  retries: int = 3, timeout: float = 25.0, js_runtimes: dict | None = None, quality: str | None = None) -> dict:
    opts = dict(dlopts.download_options(audio_format, quality))
    opts.update({
        "outtmpl": {"default": str(work_dir / "%(id)s.%(ext)s")},
        "noplaylist": True,
        "overwrites": True,
        "windowsfilenames": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "no_color": True,
        "logger": _YdlLogger(),
        "retries": int(retries),
        "fragment_retries": int(retries),
        "extractor_retries": int(retries),
        "socket_timeout": float(timeout),
        "writethumbnail": False,
        "writeinfojson": False,
    })
    if ffmpeg_location:
        opts["ffmpeg_location"] = str(ffmpeg_location)
    if js_runtimes:
        opts["js_runtimes"] = js_runtimes
    if tracker is not None:
        opts["progress_hooks"] = [tracker.progress_hook]
        opts["postprocessor_hooks"] = [tracker.postprocessor_hook]
    return opts


@dataclass
class DownloadResult:
    path: str
    video_id: str | None
    url: str
    audio_format: str
    title: str = ""
    uploader: str = ""
    duration: float | None = None
    size: int = 0
    source_codec: str | None = None
    source_bitrate: float | None = None
    skipped: bool = False
    elapsed: float = 0.0
    ytdlp_version: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _find_output(work_dir: Path, info: dict | None, ext: str, video_id: str | None) -> Path | None:
    if info:
        for entry in [*(info.get("requested_downloads") or []), info]:
            fp = entry.get("filepath") if isinstance(entry, dict) else None
            if fp and Path(fp).is_file() and Path(fp).suffix.lower() == f".{ext}":
                return Path(fp)
    if video_id and (work_dir / f"{video_id}.{ext}").is_file():
        return work_dir / f"{video_id}.{ext}"
    found = sorted(p for p in work_dir.glob(f"*.{ext}") if p.is_file())
    return found[0] if found else None


def _remove_tree(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
    parent = path.parent
    try:
        if parent.name == WORK_DIR_NAME:
            parent.rmdir()
    except OSError:
        pass


def download_audio(
    source: str,
    dest_dir: str | Path,
    *,
    stem: str | None = None,
    audio_format: str | None = None,
    on_progress: Callable[[DownloadProgress], None] | None = None,
    cancel: threading.Event | None = None,
    ffmpeg_location: str | None = None,
    on_exists: str = "rename",
    retries: int = 3,
    timeout: float = 25.0,
    bus: EventBus | None = None,
    job_id: int | None = None,
    min_interval: float = 0.2,
    ydl_factory: Callable[[dict], ContextManager[Any]] | None = None,
    allow_any_url: bool = False,
    js_runtimes: dict | None = None,
    quality: str | None = None,
) -> DownloadResult:
    started = time.monotonic()
    url, video_id = source_url(source, allow_any_url)
    if on_exists not in EXISTS_POLICIES:
        raise ValueError(f"on_exists must be one of {', '.join(EXISTS_POLICIES)}, got {on_exists!r}")
    ext = dlopts.output_extension(audio_format)
    dest = Path(dest_dir)
    try:
        dest.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DownloadError("disk", f"cannot use the folder {dest}: {exc}", str(exc)) from exc
    final = target_path(dest, stem, ext, video_id)

    if final.exists() and on_exists == "skip":
        return DownloadResult(str(final), video_id, url, ext, size=final.stat().st_size, skipped=True)
    if cancel is not None and cancel.is_set():
        raise DownloadCancelled()
    if not ffmpeg_location and shutil.which("ffmpeg") is None:
        kind, message = classify_error("ffmpeg not found")
        raise DownloadError(kind, message)
    if ffmpeg_location and not Path(ffmpeg_location).exists():
        raise DownloadError("ffmpeg", f"ffmpeg location does not exist: {ffmpeg_location}")

    work = dest / WORK_DIR_NAME / f"{video_id or 'item'}-{uuid.uuid4().hex[:8]}"
    try:
        work.mkdir(parents=True)
    except OSError as exc:
        raise DownloadError("disk", f"cannot write in {dest}: {exc}", str(exc)) from exc

    tracker = _Tracker(on_progress, cancel, bus, job_id, min_interval)
    options = build_options(ext, work, tracker, ffmpeg_location=ffmpeg_location, retries=retries, timeout=timeout,
                           js_runtimes=js_runtimes, quality=quality)
    factory = ydl_factory or _default_factory
    try:
        tracker.emit(DownloadProgress("starting", 0.0, message="reading the video page"), force=True)
        info: dict | None = None
        try:
            with factory(options) as ydl:
                info = ydl.extract_info(url, download=True)
            tracker.check_cancel()
        except _Stop:
            raise DownloadCancelled() from None
        except DownloadError:
            raise
        except Exception as exc:
            if cancel is not None and cancel.is_set():
                raise DownloadCancelled() from None
            kind, message = classify_error(str(exc))
            log.warning("download of %s failed (%s): %s", url, kind, exc)
            raise DownloadError(kind, message, _ANSI.sub("", str(exc))) from exc
        if isinstance(info, dict) and info.get("entries"):
            entries = [e for e in info["entries"] if e]
            info = entries[0] if entries else None

        produced = _find_output(work, info, ext, video_id)
        if produced is None or produced.stat().st_size == 0:
            raise DownloadError("other", "yt-dlp finished but no audio file was produced")

        with _FINALIZE_LOCK:
            if final.exists():
                if on_exists == "overwrite":
                    final.unlink()
                else:
                    final = unique_path(final)
            try:
                shutil.move(str(produced), str(final))
            except OSError as exc:
                raise DownloadError("disk", f"could not save {final.name}: {exc}", str(exc)) from exc
    finally:
        _remove_tree(work)

    got = (info or {}).get("requested_downloads") or [info or {}]
    stream = got[0] if got and isinstance(got[0], dict) else {}
    result = DownloadResult(
        path=str(final),
        video_id=(info or {}).get("id") or video_id,
        url=url,
        audio_format=ext,
        title=str((info or {}).get("title") or ""),
        uploader=str((info or {}).get("uploader") or (info or {}).get("channel") or ""),
        duration=(info or {}).get("duration"),
        size=final.stat().st_size,
        source_codec=tracker.stream.get("acodec") or stream.get("acodec"),
        source_bitrate=tracker.stream.get("abr") or stream.get("abr"),
        elapsed=round(time.monotonic() - started, 2),
        ytdlp_version=ytdlp_version(),
    )
    tracker.emit(DownloadProgress("done", 100.0, message=final.name), force=True)
    return result
