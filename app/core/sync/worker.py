from __future__ import annotations

import os
import queue
import sys
import threading
import time
import traceback

from app.core.sync import engines
from app.core.sync.protocol import PROTOCOL_VERSION, AlignRequest, decode, encode

ORPHAN_EXIT_SECONDS = 5.0


def peak_rss_mb() -> float | None:
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                            ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                            ("PeakPagefileUsage", ctypes.c_size_t)]

            kernel, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
            c = Counters()
            c.cb = ctypes.sizeof(c)
            if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(c), c.cb):
                return None
            return round(c.PeakWorkingSetSize / 1048576, 1)
        try:
            with open("/proc/self/status", encoding="ascii") as fh:
                for line in fh:
                    if line.startswith("VmHWM:"):
                        return round(int(line.split()[1]) / 1024, 1)
        except OSError:
            pass
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(peak / (1048576 if sys.platform == "darwin" else 1024), 1)
    except Exception:
        return None


class Worker:
    def __init__(self, source, sink, engine_factory=engines.get_engine) -> None:
        self._in, self._out, self._factory = source, sink, engine_factory
        self._emit_lock = threading.Lock()
        self._commands: "queue.Queue[dict | None]" = queue.Queue()
        self._cancels: dict[object, threading.Event] = {}
        self._cancel_lock = threading.Lock()
        self._engines: dict[str, object] = {}
        self.orphaned = threading.Event()

    def emit(self, message: dict) -> None:
        with self._emit_lock:
            try:
                self._out.write(encode(message))
                self._out.flush()
            except (OSError, ValueError):
                self.orphaned.set()

    def log(self, message: str, level: str = "info") -> None:
        self.emit({"event": "log", "level": level, "message": message})

    def _cancel_all(self) -> None:
        with self._cancel_lock:
            for ev in self._cancels.values():
                ev.set()

    def _reader(self) -> None:
        try:
            for raw in self._in:
                msg = decode(raw)
                if msg is None:
                    continue
                cmd = msg.get("cmd")
                if cmd == "cancel":
                    with self._cancel_lock:
                        ev = self._cancels.get(msg.get("id"))
                    if ev is not None:
                        ev.set()
                elif cmd == "shutdown":
                    self._cancel_all()
                    self._commands.put(None)
                    return
                elif cmd in ("align", "probe", "download"):
                    with self._cancel_lock:
                        self._cancels[msg.get("id")] = threading.Event()
                    self._commands.put(msg)
        except (OSError, ValueError):
            pass
        self.orphaned.set()
        self._cancel_all()
        self._commands.put(None)
        threading.Timer(ORPHAN_EXIT_SECONDS, lambda: os._exit(2)).start()

    def _engine(self, name: str):
        if name not in self._engines:
            self._engines[name] = self._factory(name)
        return self._engines[name]

    def _service(self, msg: dict) -> None:
        rid, cmd = msg.get("id"), msg.get("cmd")
        with self._cancel_lock:
            cancel = self._cancels.setdefault(rid, threading.Event())
        try:
            engine = self._engine(str(msg.get("engine") or ""))
            if cmd == "probe":
                probe = getattr(engine, "probe", None)
                info = probe() if probe else {"engine": getattr(engine, "name", "?"), "available": True}
            else:
                download = getattr(engine, "download", None)
                if download is None:
                    raise engines.EngineError("unavailable", f"the {msg.get('engine')} engine has no models to download")
                ctx = engines.EngineContext(lambda stage, pct, text: self.emit(
                    {"event": "progress", "id": rid, "stage": stage, "percent": pct, "message": text}), cancel)
                info = download(str(msg.get("model") or ""), ctx, str(msg.get("model_dir") or ""), msg.get("options") or {})
            self.emit({"event": cmd, "id": rid, "info": info})
        except engines.Cancelled:
            self.emit({"event": "cancelled", "id": rid})
        except engines.EngineError as exc:
            self.emit({"event": "error", "id": rid, "kind": exc.kind, "message": exc.message, "detail": exc.detail})
        except Exception as exc:
            self.emit({"event": "error", "id": rid, "kind": "engine", "message": f"{type(exc).__name__}: {exc}",
                       "detail": "".join(traceback.format_exception(exc))[-2000:]})
        finally:
            with self._cancel_lock:
                self._cancels.pop(rid, None)

    def _align(self, msg: dict) -> None:
        rid = msg.get("id")
        with self._cancel_lock:
            cancel = self._cancels.setdefault(rid, threading.Event())
        started = time.monotonic()
        try:
            try:
                request = AlignRequest.from_dict(msg.get("request"))
            except ValueError as exc:
                self.emit({"event": "error", "id": rid, "kind": "bad_input", "message": str(exc), "detail": ""})
                return
            engine = self._engine(str(msg.get("engine") or ""))
            ctx = engines.EngineContext(lambda stage, pct, text: self.emit(
                {"event": "progress", "id": rid, "stage": stage, "percent": pct, "message": text}), cancel)
            ctx.check_cancel()
            result = engine.align(request, ctx)
            ctx.check_cancel()
            result.elapsed = result.elapsed or round(time.monotonic() - started, 3)
            result.peak_rss_mb = peak_rss_mb()
            self.emit({"event": "result", "id": rid, "result": result.to_dict()})
        except engines.Cancelled:
            self.emit({"event": "cancelled", "id": rid})
        except engines.EngineError as exc:
            self.emit({"event": "error", "id": rid, "kind": exc.kind, "message": exc.message, "detail": exc.detail})
        except MemoryError as exc:
            self.emit({"event": "error", "id": rid, "kind": "memory", "message": "the sync engine ran out of memory (try a smaller model)", "detail": str(exc)})
        except Exception as exc:
            self.emit({"event": "error", "id": rid, "kind": "engine", "message": f"{type(exc).__name__}: {exc}",
                       "detail": "".join(traceback.format_exception(exc))[-2000:]})
        finally:
            with self._cancel_lock:
                self._cancels.pop(rid, None)

    def serve(self) -> int:
        self.emit({"event": "ready", "protocol": PROTOCOL_VERSION, "pid": os.getpid(), "python": sys.version.split()[0]})
        threading.Thread(target=self._reader, name="sync-reader", daemon=True).start()
        while True:
            msg = self._commands.get()
            if msg is None:
                return 0
            (self._align if msg.get("cmd") == "align" else self._service)(msg)
            if self.orphaned.is_set():
                return 0


def main() -> int:
    protocol = os.fdopen(os.dup(1), "wb", buffering=0)
    commands = os.fdopen(os.dup(0), "rb")
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.close(devnull)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return Worker(commands, protocol).serve()


if __name__ == "__main__":
    raise SystemExit(main())
