from __future__ import annotations

import hashlib
import os
import sys
import threading
import time
from typing import Callable

from app.core.sync.protocol import AlignedLine, AlignRequest, AlignResult


class Cancelled(Exception):
    pass


class EngineError(Exception):

    def __init__(self, kind: str, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.kind, self.message, self.detail = kind, message, detail


class EngineContext:
    def __init__(self, progress: Callable[[str, float | None, str], None], cancel: threading.Event) -> None:
        self._progress, self.cancel = progress, cancel

    def progress(self, stage: str, percent: float | None = None, message: str = "") -> None:
        self._progress(stage, percent, message)

    def check_cancel(self) -> None:
        if self.cancel.is_set():
            raise Cancelled()

    def sleep(self, seconds: float, step: float = 0.02) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.check_cancel()
            time.sleep(min(step, max(0.0, end - time.monotonic())))


def text_digest(lines: list[str]) -> str:
    return hashlib.sha1("\n".join(lines).encode("utf-8")).hexdigest()


class SelfTestEngine:
    name = "selftest"

    def probe(self) -> dict:
        return {"engine": self.name, "available": True}

    def download(self, name: str, ctx: EngineContext, model_dir: str, options: dict | None = None) -> dict:
        o = options or {}
        os.makedirs(model_dir, exist_ok=True)
        target = os.path.join(model_dir, f"{name}.pt")
        part = target + ".part"
        steps = 30
        try:
            with open(part, "wb") as out:
                for i in range(steps):
                    ctx.check_cancel()
                    out.write(b"\0" * 100_000)
                    ctx.progress("downloading model", 100.0 * (i + 1) / steps, f"{(i + 1) * 100_000 / 1e6:.1f} of 3.0 MB")
                    time.sleep(float(o.get("seconds", 0.02)) / steps)
        except Cancelled:
            os.unlink(part)
            raise
        os.replace(part, target)
        return {"model": name, "path": target, "size": steps * 100_000, "already": False}

    def align(self, req: AlignRequest, ctx: EngineContext) -> AlignResult:
        started = time.monotonic()
        o = req.options
        mode = str(o.get("mode") or "ok")
        seconds = float(o.get("seconds") or 0.1)
        duration = float(o.get("duration") or 60.0)
        ctx.progress("loading model", 0.0, f"selftest, mode {mode}")
        if mode == "crash":
            print("selftest: about to crash on purpose", file=sys.stderr, flush=True)
            os._exit(13)
        if mode == "error":
            raise EngineError("engine", "selftest engine failed on purpose", "detail line 1\ndetail line 2")
        if mode == "memory":
            raise MemoryError("selftest memory error")
        if mode == "noise":
            print("noise on sys.stdout", flush=True)
            os.write(1, b"noise on file descriptor 1\n")
            print("noise on sys.stderr", file=sys.stderr, flush=True)
        if mode == "hang":
            while True:
                time.sleep(0.05)
        steps = 50 if mode == "slow" else 3
        for i in range(steps):
            ctx.check_cancel()
            ctx.progress("aligning", 100.0 * i / steps, f"step {i + 1} of {steps}")
            ctx.sleep(seconds / steps if mode == "slow" else 0.01)
        n = len(req.lines)
        placed = [i for i, text in enumerate(req.lines) if text.strip()]
        out = [AlignedLine(i, None) for i in range(n)]
        for rank, i in enumerate(placed):
            start = rank * duration / len(placed)
            out[i] = AlignedLine(i, round(start, 3), round(start + duration / len(placed), 3), 1.0)
        ctx.progress("aligning", 100.0, "done")
        return AlignResult(lines=out, confidence=1.0, engine=self.name, model=req.model, duration=duration,
                           elapsed=round(time.monotonic() - started, 3), notes=[f"sha1:{text_digest(req.lines)}", f"chars:{sum(map(len, req.lines))}"])


def get_engine(name: str):
    if name == "selftest":
        return SelfTestEngine()
    if name in ("stable-ts", "stable_ts"):
        from app.core.sync.stable_ts import StableTsEngine

        return StableTsEngine()
    raise EngineError("unknown_engine", f"unknown engine {name!r}")
