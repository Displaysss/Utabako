from __future__ import annotations

import json
import logging
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from app.core.cache import Cache
from app.core.events import ErrorEvent, EventBus, JobProgress, JobStateChanged
from app.core.models import Job, JobState, TrackMeta

log = logging.getLogger(__name__)

MAX_CONCURRENT_LIMIT = 4
POLL_SECONDS = 2.0
MAX_RETRY_WAIT = 1800.0

ACTIVE_STATES = (JobState.DOWNLOADING, JobState.TAGGING, JobState.LYRICS, JobState.SYNCING, JobState.EMBEDDING)
FINISHED_STATES = (JobState.DONE, JobState.FAILED, JobState.CANCELLED)
UNFINISHED_STATES = (JobState.QUEUED, *ACTIVE_STATES)

_COLUMNS = ("id, state, input, meta_json, error, created_at, updated_at, attempts, not_before, options_json, "
            "result_json, error_kind")


class QueueBusy(RuntimeError):
    pass


def input_key(text: str) -> str:
    from app.core.meta import links

    link = links.parse_link((text or "").strip())
    if link.kind == "video" and link.video_id:
        return f"v:{link.video_id}"
    if link.kind == "playlist" and link.playlist_id:
        return f"p:{link.playlist_id}"
    return "t:" + " ".join((text or "").casefold().split())


def retry_delay(base: float, attempt: int) -> float:
    return min(MAX_RETRY_WAIT, base * (4 ** max(0, attempt - 1)))


def _loads(text: str | None, default):
    if not text:
        return default
    try:
        value = json.loads(text)
    except ValueError:
        return default
    return value if isinstance(value, type(default)) else default


def _row_to_job(row: tuple) -> Job:
    (jid, state, text, meta_json, error, created, updated, attempts, not_before, options_json, result_json, error_kind) = row
    try:
        st = JobState(state)
    except ValueError:
        st = JobState.FAILED
    meta = None
    if meta_json:
        try:
            meta = TrackMeta.from_dict(json.loads(meta_json))
        except (ValueError, TypeError):
            meta = None
    return Job(input=text, id=jid, state=st, meta=meta, error=error, created_at=created, updated_at=updated,
               attempts=attempts or 0, not_before=not_before or 0.0, options=_loads(options_json, {}),
               result=_loads(result_json, {}), error_kind=error_kind)


class _ProcessLock:

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._fh = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")
        try:
            if _lock_file(fh):
                self._fh = fh
                return True
        except OSError:
            pass
        fh.close()
        return False

    def release(self) -> None:
        if self._fh is not None:
            try:
                _unlock_file(self._fh)
            except OSError:
                pass
            self._fh.close()
            self._fh = None


try:
    import msvcrt

    def _lock_file(fh) -> bool:
        fh.seek(0)
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock_file(fh) -> None:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
except ImportError:
    import fcntl

    def _lock_file(fh) -> bool:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock_file(fh) -> None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


class JobContext:

    def __init__(self, queue: "JobQueue", job: Job) -> None:
        self._queue = queue
        self.job = job
        self.cancel = threading.Event()
        self.shutting_down = False

    def report(self, stage: str, percent: float | None = None, message: str = "", **extra: Any) -> None:
        self._queue._report(self.job.id, stage, percent, message, extra)

    def set_state(self, state: JobState) -> None:
        self._queue._set_active_state(self.job.id, state)

    def set_meta(self, meta: TrackMeta) -> None:
        self._queue._set_meta(self.job.id, meta)

    def publish(self, event: Any) -> None:
        self._queue.bus.publish(event)


Runner = Callable[[Job, JobContext], "dict | None"]


class JobQueue:
    def __init__(
        self,
        cache: Cache,
        runner: Runner,
        *,
        bus: EventBus | None = None,
        max_concurrent: int = 2,
        max_attempts: int = 3,
        retry_base: float = 30.0,
        clock: Callable[[], float] = time.time,
        lock_path: Path | str | None = None,
        poll: float = POLL_SECONDS,
    ) -> None:
        self._cache = cache
        self._runner = runner
        self.bus = bus or EventBus()
        self._clock = clock
        self._poll = poll
        self.max_attempts = max(1, int(max_attempts))
        self.retry_base = float(retry_base)
        self._limit = max(1, min(MAX_CONCURRENT_LIMIT, int(max_concurrent)))
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._active: dict[int, JobContext] = {}
        self._threads: dict[int, threading.Thread] = {}
        self._live: dict[int, dict] = {}
        self._dispatcher: threading.Thread | None = None
        self._stopping = False
        self._paused = False
        self._process_lock = _ProcessLock(Path(lock_path)) if lock_path else None

    def get(self, job_id: int) -> Job | None:
        rows = self._cache.query(f"SELECT {_COLUMNS} FROM jobs WHERE id=?", (job_id,))
        return _row_to_job(rows[0]) if rows else None

    def list(self, states: Iterable[JobState] | None = None, *, limit: int | None = None, newest_first: bool = False) -> list[Job]:
        sql = f"SELECT {_COLUMNS} FROM jobs"
        params: tuple = ()
        if states is not None:
            names = tuple(s.value for s in states)
            if not names:
                return []
            sql += f" WHERE state IN ({','.join('?' * len(names))})"
            params = names
        sql += " ORDER BY id " + ("DESC" if newest_first else "ASC")
        if limit is not None:
            sql += " LIMIT ?"
            params = (*params, int(limit))
        return [_row_to_job(r) for r in self._cache.query(sql, params)]

    def counts(self) -> dict[str, int]:
        out = {s.value: 0 for s in JobState}
        for state, n in self._cache.query("SELECT state, COUNT(*) FROM jobs GROUP BY state"):
            out[state] = n
        return out

    def live(self, job_id: int) -> dict | None:
        with self._lock:
            value = self._live.get(job_id)
            return dict(value) if value else None

    def is_waiting_retry(self, job: Job) -> bool:
        return job.state == JobState.QUEUED and job.not_before > self._clock()

    @property
    def max_concurrent(self) -> int:
        return self._limit

    @property
    def paused(self) -> bool:
        return self._paused

    def add(self, input: str, options: dict | None = None, *, dedupe: bool = True) -> tuple[Job, bool]:
        text = (input or "").strip()
        if not text:
            raise ValueError("nothing to add: the input is empty")
        key = input_key(text)
        with self._lock:
            if dedupe:
                for existing in self.list(UNFINISHED_STATES):
                    if input_key(existing.input) == key:
                        return existing, False
            now = self._clock()
            _, new_id = self._cache.execute(
                "INSERT INTO jobs (state, input, options_json, created_at, updated_at) VALUES (?,?,?,?,?)",
                (JobState.QUEUED.value, text, json.dumps(options or {}, ensure_ascii=False), now, now))
            job = self.get(new_id)
        self.bus.publish(JobStateChanged(new_id, "", JobState.QUEUED.value))
        self._wake()
        return job, True

    def cancel(self, job_id: int) -> str:
        with self._lock:
            job = self.get(job_id)
            if job is None:
                return "not found"
            if job.state.finished:
                return "finished"
            ctx = self._active.get(job_id)
            if ctx is not None:
                ctx.cancel.set()
                return "cancelling"
            if job.state in ACTIVE_STATES:
                return "running elsewhere"
            old = self._set(job_id, JobState.CANCELLED, error="cancelled", error_kind="cancelled", not_before=0)
        self._announce(job_id, old, JobState.CANCELLED)
        return "cancelled"

    def cancel_all(self) -> int:
        n = 0
        for job in self.list(UNFINISHED_STATES):
            if self.cancel(job.id) in ("cancelled", "cancelling"):
                n += 1
        return n

    def retry(self, job_id: int) -> bool:
        with self._lock:
            job = self.get(job_id)
            if job is None or job.state not in (JobState.FAILED, JobState.CANCELLED):
                return False
            old = self._set(job_id, JobState.QUEUED, error=None, error_kind=None, attempts=0, not_before=0, result_json=None)
        self._announce(job_id, old, JobState.QUEUED)
        self._wake()
        return True

    def retry_failed(self) -> int:
        return sum(1 for j in self.list([JobState.FAILED]) if self.retry(j.id))

    def remove(self, job_id: int) -> bool:
        with self._lock:
            job = self.get(job_id)
            if job is None or not job.state.finished:
                return False
            self._cache.execute("DELETE FROM jobs WHERE id=?", (job_id,))
            self._live.pop(job_id, None)
        return True

    def clear_finished(self, states: Iterable[JobState] = (JobState.DONE,)) -> int:
        wanted = [s for s in states if s.finished]
        if not wanted:
            return 0
        with self._lock:
            ids = [j.id for j in self.list(wanted)]
            for jid in ids:
                self._cache.execute("DELETE FROM jobs WHERE id=?", (jid,))
                self._live.pop(jid, None)
        return len(ids)

    def set_max_concurrent(self, n: int) -> None:
        with self._lock:
            self._limit = max(1, min(MAX_CONCURRENT_LIMIT, int(n)))
            self._cond.notify_all()

    def pause(self) -> None:
        with self._lock:
            self._paused = True

    def resume(self) -> None:
        with self._lock:
            self._paused = False
            self._cond.notify_all()

    def start(self) -> None:
        with self._lock:
            if self._dispatcher is not None and self._dispatcher.is_alive():
                return
            if self._process_lock is not None and not self._process_lock.acquire():
                raise QueueBusy("another Utabako is already running the queue")
            self._stopping = False
            self.recover()
            self._dispatcher = threading.Thread(target=self._loop, name="utabako-queue", daemon=True)
            self._dispatcher.start()

    def stop(self, timeout: float | None = 10.0) -> None:
        with self._lock:
            self._stopping = True
            for ctx in self._active.values():
                ctx.shutting_down = True
                ctx.cancel.set()
            threads = list(self._threads.values())
            dispatcher = self._dispatcher
            self._cond.notify_all()
        deadline = None if timeout is None else time.monotonic() + timeout
        for t in [*threads, *([dispatcher] if dispatcher else [])]:
            t.join(None if deadline is None else max(0.0, deadline - time.monotonic()))
        with self._lock:
            self._dispatcher = None
        if self._process_lock is not None:
            self._process_lock.release()

    def wait_idle(self, timeout: float | None = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cond:
            while True:
                if not self._active and not self._cache.query("SELECT 1 FROM jobs WHERE state=? LIMIT 1", (JobState.QUEUED.value,)):
                    return True
                if self._stopping:
                    return False
                left = None if deadline is None else deadline - time.monotonic()
                if left is not None and left <= 0:
                    return False
                self._cond.wait(0.1 if left is None else min(0.1, left))

    def recover(self) -> int:
        n = 0
        with self._lock:
            stale = [j for j in self.list(ACTIVE_STATES) if j.id not in self._active]
            for job in stale:
                old = self._set(job.id, JobState.QUEUED, attempts=max(0, job.attempts - 1), not_before=0)
                self._announce(job.id, old, JobState.QUEUED)
                out = job.options.get("out")
                if out:
                    self._remove_work_folders(Path(out))
                n += 1
        if n:
            log.info("queue: %d job(s) were running when the program stopped; queued again", n)
        return n

    @staticmethod
    def _remove_work_folders(dest: Path) -> None:
        from app.core.download.ytdlp import WORK_DIR_NAME

        work = dest / WORK_DIR_NAME
        try:
            if work.is_dir():
                shutil.rmtree(work, ignore_errors=True)
        except OSError:
            pass

    def _wake(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def _set(self, job_id: int, state: JobState, **columns: Any) -> str:
        rows = self._cache.query("SELECT state FROM jobs WHERE id=?", (job_id,))
        old = rows[0][0] if rows else ""
        sets = ["state=?", "updated_at=?"]
        params: list[Any] = [state.value, self._clock()]
        for name, value in columns.items():
            if name not in ("error", "error_kind", "attempts", "not_before", "result_json", "meta_json", "options_json"):
                raise ValueError(f"unknown job column: {name}")
            sets.append(f"{name}=?")
            params.append(value)
        params.append(job_id)
        self._cache.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id=?", tuple(params))
        return old

    def _announce(self, job_id: int, old: str, new: JobState) -> None:
        if old != new.value:
            self.bus.publish(JobStateChanged(job_id, old, new.value))

    def _report(self, job_id: int, stage: str, percent: float | None, message: str, extra: dict) -> None:
        info = {"stage": stage, "percent": percent, "message": message, **extra}
        with self._lock:
            self._live[job_id] = info
        self.bus.publish(JobProgress(job_id, stage, float(percent or 0.0), message))

    def _set_active_state(self, job_id: int, state: JobState) -> None:
        if state not in ACTIVE_STATES:
            raise ValueError(f"{state.value} is not a running state")
        with self._lock:
            old = self._set(job_id, state)
        self._announce(job_id, old, state)

    def _set_meta(self, job_id: int, meta: TrackMeta) -> None:
        with self._lock:
            rows = self._cache.query("SELECT state FROM jobs WHERE id=?", (job_id,))
            if rows:
                self._cache.execute("UPDATE jobs SET meta_json=?, updated_at=? WHERE id=?",
                                    (json.dumps(meta.to_dict(), ensure_ascii=False), self._clock(), job_id))

    def _next_wait(self) -> float:
        rows = self._cache.query("SELECT MIN(not_before) FROM jobs WHERE state=?", (JobState.QUEUED.value,))
        nearest = rows[0][0] if rows and rows[0][0] is not None else None
        if nearest is None:
            return self._poll
        return max(0.01, min(self._poll, nearest - self._clock()))

    def _claim_next(self) -> Job | None:
        now = self._clock()
        for (jid,) in self._cache.query("SELECT id FROM jobs WHERE state=? AND not_before<=? ORDER BY id LIMIT 5",
                                         (JobState.QUEUED.value, now)):
            changed, _ = self._cache.execute(
                "UPDATE jobs SET state=?, attempts=attempts+1, updated_at=? WHERE id=? AND state=?",
                (JobState.DOWNLOADING.value, now, jid, JobState.QUEUED.value))
            if changed:
                return self.get(jid)
        return None

    def _loop(self) -> None:
        while True:
            started: tuple[Job, JobContext] | None = None
            with self._cond:
                if self._stopping:
                    return
                if not self._paused and len(self._active) < self._limit:
                    job = self._claim_next()
                    if job is not None:
                        ctx = JobContext(self, job)
                        self._active[job.id] = ctx
                        self._live.pop(job.id, None)
                        thread = threading.Thread(target=self._work, args=(job, ctx), name=f"utabako-job-{job.id}", daemon=True)
                        self._threads[job.id] = thread
                        started = (job, ctx)
                if started is None:
                    self._cond.wait(self._next_wait() if not self._paused else self._poll)
                    continue
            job, ctx = started
            self.bus.publish(JobStateChanged(job.id, JobState.QUEUED.value, JobState.DOWNLOADING.value))
            self._threads[job.id].start()

    def _work(self, job: Job, ctx: JobContext) -> None:
        outcome: tuple[str, Any] = ("failed", ("other", "the job stopped for an unknown reason", ""))
        try:
            result = self._runner(job, ctx)
            outcome = ("done", result or {})
        except Exception as exc:
            outcome = self._classify(exc, ctx)
        try:
            self._finish(job, ctx, outcome)
        except Exception:
            log.exception("queue: could not save the end of job %s", job.id)
        finally:
            with self._cond:
                self._active.pop(job.id, None)
                self._threads.pop(job.id, None)
                self._cond.notify_all()

    @staticmethod
    def _classify(exc: Exception, ctx: JobContext) -> tuple[str, Any]:
        from app.core.download.ytdlp import DownloadCancelled, DownloadError

        if isinstance(exc, DownloadCancelled) or ctx.cancel.is_set():
            return ("cancelled", None)
        if isinstance(exc, DownloadError):
            return ("error", exc)
        if isinstance(exc, ValueError):
            return ("failed", ("input", str(exc), ""))
        log.exception("queue: job %s raised %s", ctx.job.id, type(exc).__name__)
        return ("failed", ("other", f"unexpected error: {exc}", repr(exc)))

    def _finish(self, job: Job, ctx: JobContext, outcome: tuple[str, Any]) -> None:
        kind, payload = outcome
        event: Any = None
        with self._lock:
            current = self.get(job.id)
            attempts = current.attempts if current else job.attempts
            if kind == "done":
                old = self._set(job.id, JobState.DONE, error=None, error_kind=None, not_before=0,
                                result_json=json.dumps(payload, ensure_ascii=False, default=str))
                new = JobState.DONE
            elif kind == "cancelled":
                if ctx.shutting_down:
                    old = self._set(job.id, JobState.QUEUED, attempts=max(0, attempts - 1), not_before=0, error=None, error_kind=None)
                    new = JobState.QUEUED
                else:
                    old = self._set(job.id, JobState.CANCELLED, error="cancelled", error_kind="cancelled", not_before=0)
                    new = JobState.CANCELLED
            else:
                if kind == "error":
                    err = payload
                    k, message, detail, retryable = err.kind, err.message, err.detail, err.retryable
                else:
                    k, message, detail = payload
                    retryable = False
                if retryable and attempts < self.max_attempts and not ctx.shutting_down:
                    wait = retry_delay(self.retry_base, attempts)
                    old = self._set(job.id, JobState.QUEUED, error=message, error_kind=k,
                                    not_before=self._clock() + wait)
                    new = JobState.QUEUED
                    note = f"try {attempts} of {self.max_attempts} failed ({k}); trying again in {wait:.0f} s"
                    self._live[job.id] = {"stage": "waiting", "percent": None, "message": note}
                    event = JobProgress(job.id, "waiting", 0.0, note)
                else:
                    failure = {"kind": k, "message": message, "detail": detail, "retryable": retryable, "attempts": attempts}
                    extra = getattr(payload, "extra", None) if kind == "error" else None
                    if extra:
                        failure["extra"] = extra
                    old = self._set(job.id, JobState.FAILED, error=message, error_kind=k, not_before=0,
                                    result_json=json.dumps(failure, ensure_ascii=False, default=str))
                    new = JobState.FAILED
                    event = ErrorEvent(job.id, message, detail)
            if new.finished or new == JobState.QUEUED and kind == "cancelled":
                self._live.pop(job.id, None)
        self._announce(job.id, old, new)
        if event is not None:
            self.bus.publish(event)


def make_download_runner(settings, *, ffmpeg_location: str | None = None, js_runtimes: dict | None = None,
                         ydl_factory=None, min_interval: float = 0.2) -> Runner:
    from app.core.download import ytdlp

    def run(job: Job, ctx: JobContext) -> dict:
        o = job.options or {}
        out = o.get("out") or str(settings.resolved_output_dir())

        def on_progress(p) -> None:
            ctx.report(p.stage, p.percent, p.message, speed=p.speed, eta=p.eta, downloaded=p.downloaded, total=p.total)

        res = ytdlp.download_audio(
            job.input, out, stem=o.get("name") or None, audio_format=o.get("format") or settings.audio_format, quality=o.get("quality"),
            on_progress=on_progress, cancel=ctx.cancel, ffmpeg_location=ffmpeg_location, on_exists=o.get("exists") or "rename",
            retries=settings.http_retries, timeout=settings.http_timeout, js_runtimes=js_runtimes,
            ydl_factory=ydl_factory, min_interval=min_interval, allow_any_url=bool(o.get("allow_any_url")))
        return res.to_dict()

    return run
