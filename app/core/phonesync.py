from __future__ import annotations

import logging
import queue
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

AUDIO = (".mp3", ".m4a", ".aac", ".wav")
MAX_AUDIO = 200 * 1024 * 1024
KEEP = 20
UPLOAD_SECONDS = 600


def is_paired(texts: list[str]) -> bool:
    from app.core.lyrics.romaji import has_japanese

    japanese = [i for i, text in enumerate(texts) if has_japanese(text)]
    if len(japanese) < 2:
        return False
    followed = sum(1 for i in japanese if i + 1 < len(texts) and texts[i + 1].strip() and not has_japanese(texts[i + 1]))
    return followed >= 0.8 * len(japanese)


def doc_from_text(text: str):
    from app.core.lyrics.lrc import parse_lrc
    from app.core.lyrics.romaji import has_japanese
    from app.core.models import LyricLine, LyricsDoc

    doc = parse_lrc(text, source="phone")
    if doc.synced:
        return doc
    texts = [line.text for line in doc.lines if line.text.strip()]
    paired = is_paired(texts)
    lines = []
    for text in texts:
        if paired and lines and not has_japanese(text) and has_japanese(lines[-1].text) and not lines[-1].romaji:
            lines[-1].romaji = text
        else:
            lines.append(LyricLine(None, text))
    language = "ja" if any(has_japanese(line.text) for line in lines) else None
    return LyricsDoc(lines=lines, source="phone", language=language)


class _Context:
    def __init__(self, report) -> None:
        self.cancel = threading.Event()
        self._report = report

    def set_state(self, _state) -> None:
        pass

    def report(self, _stage, percent=None, _message="", **_kw) -> None:
        self._report("Timing lyrics" if percent is None else f"Timing lyrics {int(percent)}%")


def time_lyrics(service, audio: str, job: dict, report, cancel: threading.Event) -> tuple[str, str]:
    from app.core import pipeline
    from app.core.download import tools
    from app.core.lyrics.base import TrackQuery
    from app.core.lyrics.romaji import KakasiReader, available, fill_romaji
    from app.core.tagger import embed

    ffmpeg = tools.download_tools(service.settings)[0]
    services = pipeline.build_services(service.settings, cache=service.cache, ffmpeg_location=ffmpeg, own_http=True)
    try:
        if job["lyrics"].strip():
            doc = doc_from_text(job["lyrics"])
        else:
            report("Looking for lyrics")
            artists = [job["artist"]] if job["artist"] else []
            found = services.resolver.resolve(TrackQuery(titles=[job["title"]], artists=artists,
                                                         duration=job["duration"]), use_cache=False)
            if not found.found:
                raise ValueError("No lyrics found. Paste them on your iPhone and try again.")
            doc = found.doc
        note = ""
        if not doc.synced:
            report("Timing lyrics")
            context = _Context(report)
            context.cancel = cancel
            warnings: list[str] = []
            doc, info = pipeline.auto_sync(services, doc, audio, job["duration"], context, {}, warnings, [])
            if not doc.synced:
                raise ValueError(warnings[-1] if warnings else f"Could not time the lyrics: {info.get('skipped', 'unknown reason')}")
            if info.get("needs_review"):
                note = "Timed, but check it: the PC was not very sure."
        if available() and not doc.has_romaji:
            doc = fill_romaji(doc, KakasiReader())[0]
        return embed.build_payload(doc, "jp_romaji", "compatible").text, note
    finally:
        services.close()


class SyncDesk:
    def __init__(self, service, timer=time_lyrics) -> None:
        self._service = service
        self._timer = timer
        self._lock = threading.Lock()
        self._jobs: dict[str, dict] = {}
        self._queue: queue.Queue = queue.Queue()
        self._worker: threading.Thread | None = None
        self._cancel = threading.Event()

    def create(self, name: str, title: str, artist: str, lyrics: str, duration: float | None) -> str:
        suffix = Path(name).suffix.lower()
        if suffix not in AUDIO:
            raise ValueError("unsupported audio")
        key = secrets.token_hex(8)
        with self._lock:
            stale = time.monotonic() - UPLOAD_SECONDS
            finished = [k for k, j in self._jobs.items()
                        if j["state"] in ("done", "failed") or (j["state"] == "new" and j["made"] < stale)]
            for old in finished[:max(0, len(self._jobs) - KEEP + 1)]:
                del self._jobs[old]
            if len(self._jobs) >= KEEP:
                raise ValueError("too many songs waiting")
            self._jobs[key] = {"state": "new", "message": "Waiting for the song", "lrc": "", "suffix": suffix,
                               "title": title or Path(name).stem, "artist": artist, "lyrics": lyrics,
                               "duration": duration, "made": time.monotonic()}
        return key

    def receive(self, key: str, stream, length: int) -> bool:
        with self._lock:
            job = self._jobs.get(key)
            if job is None or job["state"] != "new" or not 0 < length <= MAX_AUDIO:
                return False
            job["state"] = "receiving"
        folder = Path(tempfile.mkdtemp(prefix="utabako-sync-"))
        path = folder / f"song{job['suffix']}"
        try:
            with path.open("wb") as handle:
                left = length
                while left:
                    chunk = stream.read(min(left, 1 << 20))
                    if not chunk:
                        raise OSError("upload stopped early")
                    handle.write(chunk)
                    left -= len(chunk)
        except OSError:
            shutil.rmtree(folder, ignore_errors=True)
            job.update(state="failed", message="The song did not arrive completely.")
            return False
        job.update(state="waiting", message="Waiting on your PC")
        with self._lock:
            if self._worker is None:
                self._worker = threading.Thread(target=self._run, name="phonesync", daemon=True)
                self._worker.start()
        self._queue.put((job, path))
        return True

    def status(self, key: str) -> dict | None:
        job = self._jobs.get(key)
        return None if job is None else {k: job[k] for k in ("state", "message", "lrc")}

    def stop(self) -> None:
        self._cancel.set()

    def _run(self) -> None:
        while True:
            job, path = self._queue.get()
            try:
                self._cancel.clear()
                job.update(state="working", message="Starting")
                text, note = self._timer(self._service, str(path), job,
                                         lambda message: job.update(message=message), self._cancel)
                job.update(lrc=text, message=note, state="done")
            except Exception as exc:
                log.warning("phone auto sync failed", exc_info=True)
                job.update(message=str(exc) or "Auto sync failed.", state="failed")
            finally:
                shutil.rmtree(path.parent, ignore_errors=True)
