from __future__ import annotations

import collections
import logging
import os
import queue
import subprocess
import sys
import threading
import time
from typing import Callable

from app.core import paths
from app.core.download.ytdlp import DownloadCancelled, DownloadError
from app.core.sync.protocol import PROTOCOL_VERSION, AlignRequest, AlignResult, decode, encode

log = logging.getLogger(__name__)

START_TIMEOUT = 30.0
KILL_GRACE = 3.0
DEFAULT_TIMEOUT = 600.0
STDERR_TAIL = 40
_EOF = object()


class SyncError(DownloadError):

    def __init__(self, kind: str, message: str, detail: str = "") -> None:
        super().__init__(kind, message, detail)

    @property
    def retryable(self) -> bool:
        return False


def worker_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [paths.helper_exe(), "--sync-worker"]
    return [sys.executable, "-X", "utf8", "-m", "app.core.sync.worker"]


class SyncWorker:
    def __init__(self, *, command: list[str] | None = None, cwd: str | None = None, env: dict | None = None,
                 start_timeout: float = START_TIMEOUT, kill_grace: float = KILL_GRACE, ffmpeg_location: str | None = None) -> None:
        self.command = command or worker_command()
        self.ffmpeg_location = ffmpeg_location
        self.cwd = cwd or str(paths.PROJECT_ROOT)
        self.env = env
        self.start_timeout = start_timeout
        self.kill_grace = kill_grace
        self.info: dict = {}
        self._proc: subprocess.Popen | None = None
        self._events: "queue.Queue" = queue.Queue()
        self._stderr: collections.deque = collections.deque(maxlen=STDERR_TAIL)
        self._write_lock = threading.Lock()
        self._busy = threading.Lock()
        self._next_id = 0
        self.killed = False

    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    def start(self) -> dict:
        if self.alive:
            return self.info
        self._events = queue.Queue()
        self._stderr.clear()
        self.killed = False
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", **(self.env or {})}
        if self.ffmpeg_location:
            folder = self.ffmpeg_location if os.path.isdir(self.ffmpeg_location) else os.path.dirname(self.ffmpeg_location)
            if folder:
                env["PATH"] = folder + os.pathsep + env.get("PATH", "")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        began = time.monotonic()
        try:
            self._proc = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                          cwd=self.cwd, env=env, bufsize=0, creationflags=flags)
        except OSError as exc:
            raise SyncError("worker_start", f"the sync worker could not be started: {exc}", " ".join(self.command)) from exc
        proc, events = self._proc, self._events
        threading.Thread(target=self._read_stdout, args=(proc, events), name="sync-stdout", daemon=True).start()
        threading.Thread(target=self._read_stderr, args=(proc,), name="sync-stderr", daemon=True).start()
        deadline = time.monotonic() + self.start_timeout
        while True:
            try:
                ev = events.get(timeout=max(0.01, min(0.2, deadline - time.monotonic())))
            except queue.Empty:
                ev = None
            if ev is _EOF:
                text = "the sync worker stopped while starting" + self._exit_text(proc)
                self._close_pipes(proc)
                raise SyncError("worker_start", text, self._tail())
            if isinstance(ev, dict) and ev.get("event") == "ready":
                if ev.get("protocol") != PROTOCOL_VERSION:
                    self._end()
                    raise SyncError("protocol", f"the worker speaks protocol {ev.get('protocol')}, the app {PROTOCOL_VERSION}")
                self.info = {**ev, "start_seconds": round(time.monotonic() - began, 3)}
                return self.info
            if time.monotonic() > deadline:
                self._end()
                raise SyncError("worker_start", f"the sync worker did not start within {self.start_timeout:g} s", self._tail())

    def _read_stdout(self, proc: subprocess.Popen, events: "queue.Queue") -> None:
        try:
            for raw in iter(proc.stdout.readline, b""):
                msg = decode(raw)
                if msg is None:
                    if raw.strip():
                        self._stderr.append("stdout: " + raw.decode("utf-8", "replace").rstrip()[:300])
                    continue
                events.put(msg)
        except (OSError, ValueError):
            pass
        events.put(_EOF)

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        try:
            for raw in iter(proc.stderr.readline, b""):
                text = raw.decode("utf-8", "replace").rstrip()
                if text:
                    self._stderr.append(text[:300])
                    log.debug("sync worker: %s", text)
        except (OSError, ValueError):
            pass

    def _tail(self) -> str:
        return "\n".join(self._stderr)

    @staticmethod
    def _exit_text(proc: subprocess.Popen) -> str:
        try:
            code = proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            return ""
        return f" (exit code {code})"

    def _send(self, message: dict) -> bool:
        proc = self._proc
        if proc is None or proc.stdin is None:
            return False
        try:
            with self._write_lock:
                proc.stdin.write(encode(message))
                proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def _end(self) -> None:
        proc = self._proc
        if proc is None:
            return
        self.killed = True
        for stop in (proc.terminate, proc.kill):
            if proc.poll() is not None:
                break
            try:
                stop()
            except OSError:
                pass
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                pass
        self._close_pipes(proc)

    @staticmethod
    def _close_pipes(proc: subprocess.Popen) -> None:
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if pipe is not None:
                    pipe.close()
            except (OSError, ValueError):
                pass

    def close(self) -> None:
        proc = self._proc
        if proc is None:
            return
        if proc.poll() is None:
            self._send({"cmd": "shutdown"})
            try:
                proc.wait(timeout=self.kill_grace)
            except subprocess.TimeoutExpired:
                self._end()
        self._close_pipes(proc)

    def __enter__(self) -> "SyncWorker":
        return self

    def __exit__(self, *exc) -> bool:
        self.close()
        return False

    def _exchange(self, build, end_event: str, parse, on_progress, cancel, timeout):
        with self._busy:
            self.start()
            self._next_id += 1
            rid = self._next_id
            if not self._send(build(rid)):
                self._end()
                raise SyncError("crashed", "the sync worker is not listening" + self._exit_text(self._proc), self._tail())
            proc, events = self._proc, self._events
            deadline = time.monotonic() + timeout if timeout else None
            cancel_sent: float | None = None
            while True:
                try:
                    ev = events.get(timeout=0.05)
                except queue.Empty:
                    ev = None
                now = time.monotonic()
                if ev is _EOF:
                    self._close_pipes(proc)
                    raise SyncError("crashed", "the sync worker stopped without an answer" + self._exit_text(proc), self._tail())
                if isinstance(ev, dict):
                    kind = ev.get("event")
                    if kind == "log":
                        log.log(getattr(logging, str(ev.get("level", "info")).upper(), logging.INFO), "sync worker: %s", ev.get("message"))
                    elif ev.get("id") == rid:
                        if kind == "progress":
                            if on_progress:
                                on_progress(str(ev.get("stage", "")), ev.get("percent"), str(ev.get("message", "")))
                        elif kind == end_event:
                            try:
                                return parse(ev)
                            except (KeyError, TypeError, ValueError) as exc:
                                raise SyncError("protocol", f"the worker's answer could not be read: {exc}", repr(ev)[:500]) from exc
                        elif kind == "cancelled":
                            raise DownloadCancelled("cancelled")
                        elif kind == "error":
                            raise SyncError(str(ev.get("kind") or "engine"), str(ev.get("message") or "the sync engine failed"), str(ev.get("detail") or ""))
                if cancel is not None and cancel.is_set():
                    if cancel_sent is None:
                        cancel_sent = now
                        self._send({"cmd": "cancel", "id": rid})
                    elif now - cancel_sent > self.kill_grace:
                        self._end()
                        raise DownloadCancelled("cancelled (the worker had to be ended)")
                if deadline is not None and now > deadline:
                    self._end()
                    raise SyncError("timeout", f"the worker took longer than {timeout:g} s and was stopped", self._tail())

    def align(self, request: AlignRequest, *, engine: str = "stable-ts", on_progress: Callable[[str, float | None, str], None] | None = None,
              cancel: threading.Event | None = None, timeout: float | None = DEFAULT_TIMEOUT) -> AlignResult:
        return self._exchange(lambda rid: {"cmd": "align", "id": rid, "engine": engine, "request": request.to_dict()}, "result",
                              lambda ev: AlignResult.from_dict(ev["result"]), on_progress, cancel, timeout)

    def download_model(self, model: str, model_dir: str, *, engine: str = "stable-ts", on_progress=None, cancel: threading.Event | None = None,
                       timeout: float | None = 7200.0, options: dict | None = None) -> dict:
        return self._exchange(lambda rid: {"cmd": "download", "id": rid, "engine": engine, "model": model, "model_dir": str(model_dir), "options": options or {}},
                              "download", lambda ev: dict(ev["info"]), on_progress, cancel, timeout)

    def probe(self, engine: str = "stable-ts", *, timeout: float | None = 180.0) -> dict:
        return self._exchange(lambda rid: {"cmd": "probe", "id": rid, "engine": engine}, "probe", lambda ev: dict(ev["info"]), None, None, timeout)


def run_alignment(request: AlignRequest, *, engine: str = "stable-ts", on_progress=None, cancel: threading.Event | None = None,
                  timeout: float | None = DEFAULT_TIMEOUT, **worker_kw) -> AlignResult:
    with SyncWorker(**worker_kw) as worker:
        return worker.align(request, engine=engine, on_progress=on_progress, cancel=cancel, timeout=timeout)
