from __future__ import annotations

import sys

import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from app.core import cache as cache_mod
from app.core import paths
from app.core import settings as settings_mod
from app.core.download import queue as qmod
from app.core.events import EventBus, SettingsChanged
from app.core.models import Job, JobState

log = logging.getLogger(__name__)

OPEN_STATES = (JobState.QUEUED, JobState.DOWNLOADING, JobState.TAGGING, JobState.LYRICS, JobState.SYNCING, JobState.EMBEDDING)
RUNNING_STATES = tuple(s for s in OPEN_STATES if s != JobState.QUEUED)


@dataclass(frozen=True)
class JobRow:

    id: int
    input: str
    title: str
    artist: str
    state: str
    stage: str = ""
    percent: float | None = None
    message: str = ""
    error: str = ""
    error_kind: str = ""
    waiting_retry: bool = False
    attempts: int = 0
    path: str = ""
    needs_review: bool = False
    warnings: tuple[str, ...] = ()
    speed: float | None = None
    eta: float | None = None

    @property
    def finished(self) -> bool:
        return JobState(self.state).finished

    @property
    def running(self) -> bool:
        return JobState(self.state) in RUNNING_STATES

    @property
    def display_title(self) -> str:
        return self.title or self.input


@dataclass
class AddResult:

    input: str
    job: Job | None = None
    created: bool = False
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.job is not None


def job_row(job: Job, live: dict | None = None, *, waiting_retry: bool = False) -> JobRow:
    live = live or {}
    meta = job.meta
    result = job.result or {}
    sync = result.get("sync") or {}
    percent = live.get("percent")
    return JobRow(
        id=int(job.id or 0), input=job.input,
        title=meta.title if meta else "", artist=meta.artist_line if meta else "",
        state=job.state.value, stage=str(live.get("stage") or ""), percent=None if percent is None else float(percent),
        message=str(live.get("message") or ""), error=job.error or "" if job.state != JobState.DONE else "",
        error_kind=job.error_kind or "", waiting_retry=waiting_retry, attempts=job.attempts,
        path=str(result.get("path") or ""), needs_review=bool(sync.get("needs_review")),
        warnings=tuple(str(w) for w in result.get("warnings") or ()),
        speed=live.get("speed"), eta=live.get("eta"))


@dataclass
class QueueStatus:

    counts: dict[str, int] = field(default_factory=dict)
    paused: bool = False
    owner: bool = True

    @property
    def running(self) -> int:
        return sum(self.counts.get(s.value, 0) for s in RUNNING_STATES)

    @property
    def waiting(self) -> int:
        return self.counts.get(JobState.QUEUED.value, 0)

    @property
    def failed(self) -> int:
        return self.counts.get(JobState.FAILED.value, 0)

    @property
    def idle(self) -> bool:
        return self.running == 0 and self.waiting == 0

    def summary(self) -> str:
        if self.idle:
            return "Queue idle"
        parts = []
        if self.running:
            parts.append(f"{self.running} running")
        if self.waiting:
            parts.append(f"{self.waiting} waiting")
        text = " · ".join(parts)
        return text + (" (paused)" if self.paused else "")


class CoreService:

    def __init__(self, settings=None, *, cache=None, runner=None, runner_factory: Callable[[], Any] | None = None,
                 bus: EventBus | None = None, lock_path: Path | str | None = None, settings_path: Path | None = None,
                 retry_base: float | None = None, persist_settings: bool = True) -> None:
        self._settings_path = settings_path
        self.settings = settings if settings is not None else settings_mod.load(settings_path)
        self._cache = cache
        self._owns_cache = cache is None
        self._runner = runner
        self._runner_factory = runner_factory
        self._runner_lock = threading.Lock()
        self._lock_path = lock_path
        self._retry_base = retry_base
        self._persist = persist_settings
        self.bus = bus or EventBus()
        self.queue: qmod.JobQueue | None = None
        self._owner = False
        self.busy_reason = ""
        self._opened = False

    def open(self) -> "CoreService":
        if self._opened:
            return self
        if self._cache is None:
            self._cache = cache_mod.Cache(paths.cache_path())
        s = self.settings
        lock = self._lock_path if self._lock_path is not None else paths.data_dir() / "queue.lock"
        self.queue = qmod.JobQueue(
            self._cache, self._run_job, bus=self.bus, max_concurrent=s.max_concurrent_downloads,
            max_attempts=s.queue_max_attempts, retry_base=self._retry_base if self._retry_base is not None else s.queue_retry_delay,
            lock_path=lock)
        self._opened = True
        return self

    def start(self) -> bool:
        self._need_open()
        try:
            self.queue.start()
        except qmod.QueueBusy as exc:
            self._owner = False
            self.busy_reason = str(exc)
            log.warning("queue not started: %s", exc)
            return False
        self._owner = True
        self.busy_reason = ""
        return True

    def stop(self, timeout: float | None = 10.0) -> None:
        if self.queue is not None:
            self.queue.stop(timeout)
        self._owner = False

    def close(self, timeout: float | None = 10.0) -> None:
        self.stop(timeout)
        runner = self._runner
        closer = getattr(runner, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:
                log.exception("closing the pipeline failed")
        if self._owns_cache and self._cache is not None:
            self._cache.close()
            self._cache = None
        self._opened = False

    def __enter__(self) -> "CoreService":
        return self.open()

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def cache(self):
        self._need_open()
        return self._cache

    @property
    def queue_owner(self) -> bool:
        return self._owner

    def _need_open(self) -> None:
        if not self._opened:
            self.open()

    def _run_job(self, job: Job, ctx) -> dict | None:
        return self._pipeline_runner()(job, ctx)

    def _pipeline_runner(self):
        with self._runner_lock:
            if self._runner is None:
                self._runner = (self._runner_factory or self._default_runner)()
            return self._runner

    def _default_runner(self):
        from app.core import pipeline
        from app.core.download import tools

        ffmpeg_location, js_runtimes = tools.download_tools(self.settings)
        return pipeline.make_pipeline_runner(self.settings, cache=self._cache, ffmpeg_location=ffmpeg_location, js_runtimes=js_runtimes)

    def jobs(self, states: Iterable[JobState] | None = None, *, limit: int | None = None, newest_first: bool = False) -> list[JobRow]:
        self._need_open()
        q = self.queue
        return [self._row(j) for j in q.list(states, limit=limit, newest_first=newest_first)]

    def job(self, job_id: int) -> JobRow | None:
        self._need_open()
        j = self.queue.get(job_id)
        return self._row(j) if j else None

    def full_job(self, job_id: int) -> Job | None:
        self._need_open()
        return self.queue.get(job_id)

    def _row(self, job: Job) -> JobRow:
        q = self.queue
        return job_row(job, q.live(job.id) if job.state in RUNNING_STATES else None, waiting_retry=q.is_waiting_retry(job))

    def progress_of(self, job_id: int) -> dict | None:
        self._need_open()
        return self.queue.live(job_id)

    def status(self) -> QueueStatus:
        self._need_open()
        q = self.queue
        return QueueStatus(counts=q.counts(), paused=q.paused, owner=self._owner)

    def default_options(self) -> dict:
        return {"out": str(self.settings.resolved_output_dir()), "format": self.settings.audio_format}

    def add_inputs(self, inputs: Iterable[str], options: dict | None = None, *, dedupe: bool = True) -> list[AddResult]:
        from app.core import pipeline

        self._need_open()
        opts = {**self.default_options(), **{k: v for k, v in (options or {}).items() if v is not None}}
        out: list[AddResult] = []
        for raw in inputs:
            text = (raw or "").strip()
            if not text:
                continue
            try:
                pipeline.check_input(text)
            except ValueError as exc:
                out.append(AddResult(text, error=str(exc)))
                continue
            job, created = self.queue.add(text, dict(opts), dedupe=dedupe)
            out.append(AddResult(text, job=job, created=created))
        return out

    def cancel(self, job_id: int) -> str:
        self._need_open()
        return self.queue.cancel(job_id)

    def cancel_all(self) -> int:
        self._need_open()
        return self.queue.cancel_all()

    def retry(self, job_id: int) -> bool:
        self._need_open()
        return self.queue.retry(job_id)

    def retry_failed(self) -> int:
        self._need_open()
        return self.queue.retry_failed()

    def remove(self, job_id: int) -> bool:
        self._need_open()
        return self.queue.remove(job_id)

    def clear_finished(self, *, failed: bool = False, cancelled: bool = True) -> int:
        self._need_open()
        states = [JobState.DONE]
        if cancelled:
            states.append(JobState.CANCELLED)
        if failed:
            states.append(JobState.FAILED)
        return self.queue.clear_finished(states)

    def pause(self) -> None:
        self._need_open()
        self.queue.pause()

    def resume(self) -> None:
        self._need_open()
        self.queue.resume()

    @property
    def paused(self) -> bool:
        return bool(self.queue and self.queue.paused)

    def has_active_jobs(self) -> bool:
        self._need_open()
        return any(self.queue.counts().get(s.value, 0) for s in RUNNING_STATES)

    def update_settings(self, **changes: Any) -> tuple[str, ...]:
        clean = {k: settings_mod.Settings.coerce(k, v) for k, v in changes.items()}
        changed = tuple(k for k, v in clean.items() if getattr(self.settings, k) != v)
        if not changed:
            return ()
        for k in changed:
            setattr(self.settings, k, clean[k])
        if self._persist:
            settings_mod.save(self.settings, self._settings_path)
        if "max_concurrent_downloads" in changed and self.queue is not None:
            self.queue.set_max_concurrent(self.settings.max_concurrent_downloads)
        self.bus.publish(SettingsChanged(changed))
        return changed

    def reload_settings(self) -> tuple[str, ...]:
        fresh = settings_mod.load(self._settings_path)
        return self.update_settings(**{k: getattr(fresh, k) for k in settings_mod.Settings.names()})

    def update_ytdlp(self) -> str:
        if getattr(sys, "frozen", False):
            from app.core.download import frozen_update

            return frozen_update.update()
        from app.core.download import tools

        report = tools.update_ytdlp()
        if report.action == "updated":
            return f"yt-dlp {report.after} installed. Restart Utabako to use it."
        if report.action == "none" and report.latest:
            return f"yt-dlp {report.before} is already the newest."
        return "; ".join(report.notes) or f"yt-dlp: {report.action}"

    def tool_report(self) -> dict:
        from app.core.download import tools, ytdlp

        return {"ffmpeg": tools.find_ffmpeg(self.settings.ffmpeg_path), "js_runtime": tools.find_js_runtime(), "yt_dlp": ytdlp.ytdlp_version()}

    def data_dir(self) -> Path:
        return paths.data_dir()

    def output_dir(self) -> Path:
        return self.settings.resolved_output_dir()

    def now(self) -> float:
        return time.time()
