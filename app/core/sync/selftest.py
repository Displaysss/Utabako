from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass

from app.core.download.ytdlp import DownloadCancelled
from app.core.sync import engines
from app.core.sync.client import SyncError, SyncWorker
from app.core.sync.protocol import AlignRequest

LINES = ["千本桜 夜ニ紛レ", 'quotes "double" and \'single\'', "back\\slash and\ttab", "emoji 🎵 and ひらがな カタカナ", "", "last line"]


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    seconds: float = 0.0


def _request(**options) -> AlignRequest:
    return AlignRequest("selftest.mp3", list(LINES), language="ja", model="base", options=options)


def run_selftest(kill_grace: float = 1.0, command: list[str] | None = None) -> list[Check]:
    checks: list[Check] = []
    worker = SyncWorker(kill_grace=kill_grace, command=command)

    def check(name: str, body) -> None:
        began = time.monotonic()
        try:
            detail = body() or ""
            checks.append(Check(name, True, detail, time.monotonic() - began))
        except AssertionError as exc:
            checks.append(Check(name, False, str(exc) or "assertion failed", time.monotonic() - began))
        except Exception as exc:
            checks.append(Check(name, False, f"{type(exc).__name__}: {exc}", time.monotonic() - began))

    def expect_error(kind: str, request: AlignRequest, timeout: float = 10.0) -> SyncError:
        try:
            worker.align(request, engine="selftest", timeout=timeout)
        except SyncError as exc:
            assert exc.kind == kind, f"error kind {exc.kind!r} instead of {kind!r}: {exc.message}"
            return exc
        raise AssertionError(f"no error (expected {kind})")

    pids: list[int] = []

    def start():
        info = worker.start()
        pids.append(info["pid"])
        assert worker.alive and info["pid"] != os.getpid(), "the worker is not a separate process"
        return f"pid {info['pid']}, Python {info['python']}, ready in {info['start_seconds']:.2f} s"

    def normal():
        seen: list[str] = []
        res = worker.align(_request(duration=30, seconds=0.2), engine="selftest", on_progress=lambda s, p, m: seen.append(s), timeout=15)
        assert seen and "aligning" in seen, "no progress events arrived"
        assert res.placed == len([x for x in LINES if x.strip()]), f"{res.placed} lines placed"
        assert res.monotonic, "line times go backwards"
        assert f"sha1:{engines.text_digest(LINES)}" in res.notes, "the lyric text was changed on its way through the pipe"
        mem = f", worker peak {res.peak_rss_mb:.0f} MB" if res.peak_rss_mb else ""
        return f"{len(seen)} progress events, text intact (Japanese, emoji, quotes, tab){mem}"

    def noise():
        res = worker.align(_request(mode="noise"), engine="selftest", timeout=10)
        assert res.placed > 0
        return "prints from the engine did not damage the protocol"

    def cancel_soft():
        ev = threading.Event()
        threading.Timer(0.3, ev.set).start()
        began = time.monotonic()
        try:
            worker.align(_request(mode="slow", seconds=30), engine="selftest", cancel=ev, timeout=20)
        except DownloadCancelled:
            took = time.monotonic() - began
            assert worker.alive, "the worker was ended although the engine listened"
            assert took < 2.0, f"cancel took {took:.1f} s"
            return f"stopped in {took:.2f} s, the worker kept running"
        raise AssertionError("no cancel")

    def cancel_hard():
        ev = threading.Event()
        threading.Timer(0.3, ev.set).start()
        began = time.monotonic()
        try:
            worker.align(_request(mode="hang"), engine="selftest", cancel=ev, timeout=20)
        except DownloadCancelled:
            took = time.monotonic() - began
            assert not worker.alive, "the process is still running"
            return f"an engine that ignores cancel was ended after {took:.1f} s"
        raise AssertionError("no cancel")

    def restart():
        before = pids[-1]
        res = worker.align(_request(), engine="selftest", timeout=10)
        pids.append(worker.pid)
        assert res.placed > 0 and worker.pid != before, "the worker was not started again"
        return f"new process {worker.pid} after the old one was ended"

    def timeout():
        began = time.monotonic()
        expect_error("timeout", _request(mode="slow", seconds=30), timeout=1.0)
        assert not worker.alive, "the process is still running"
        return f"stopped after {time.monotonic() - began:.1f} s, process ended"

    def crash():
        err = expect_error("crashed", _request(mode="crash"))
        assert "13" in err.message and "crash on purpose" in err.detail, f"report lacks exit code or stderr: {err.message!r} / {err.detail!r}"
        return "exit code and the worker's last words are in the report; the app is fine"

    def engine_error():
        err = expect_error("engine", _request(mode="error"))
        assert "detail line 2" in err.detail
        return "engine failure arrives with its message and details"

    def bad_input():
        expect_error("bad_input", AlignRequest("x.mp3", ["   "], options={}))
        return "an empty request is refused by the worker"

    def real_engine():
        try:
            worker.align(AlignRequest("/no/such/file.mp3", ["x"]), engine="stable-ts", timeout=30)
        except SyncError as exc:
            assert exc.kind in ("bad_input", "unavailable"), f"unexpected error kind {exc.kind!r}: {exc.message}"
            return f"the stable-ts engine answers ({exc.kind}); `python run.py sync probe` shows whether it is installed"
        raise AssertionError("a missing audio file was not noticed")

    def close():
        worker.start()
        pid = worker.pid
        worker.close()
        assert not worker.alive, "the process is still running after close"
        return f"process {pid} ended on request"

    for name, body in (("start a worker process", start), ("align with progress and intact text", normal), ("noise on stdout/stderr", noise),
                       ("cancel (engine listens)", cancel_soft), ("cancel (engine hangs)", cancel_hard), ("restart after the kill", restart),
                       ("timeout", timeout), ("crash", crash), ("engine error", engine_error), ("bad request", bad_input),
                       ("real engine is wired up", real_engine), ("close", close)):
        check(name, body)
    worker.close()
    return checks
