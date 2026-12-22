from __future__ import annotations

import logging
import threading
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

log = logging.getLogger(__name__)


@dataclass
class TaskHandle:
    id: int
    cancel_flag: threading.Event = field(default_factory=threading.Event)
    finished: bool = False

    def cancel(self) -> None:
        self.cancel_flag.set()


class _Job(QRunnable):
    def __init__(self, runner: "TaskRunner", handle: TaskHandle, fn: Callable, wants_cancel: bool) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._runner, self._handle, self._fn, self._wants_cancel = runner, handle, fn, wants_cancel

    def run(self) -> None:
        try:
            value = self._fn(self._handle.cancel_flag) if self._wants_cancel else self._fn()
            error = None
        except BaseException as exc:
            value, error = None, exc
            log.debug("background task %d failed:\n%s", self._handle.id, traceback.format_exc())
        self._runner._finished.emit(self._handle.id, value, error)


class TaskRunner(QObject):
    _finished = Signal(int, object, object)

    def __init__(self, parent: QObject | None = None, *, max_threads: int = 4) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max(1, max_threads))
        self._next = 0
        self._waiting: dict[int, tuple[TaskHandle, Callable | None, Callable | None]] = {}
        self._finished.connect(self._deliver)

    def submit(self, fn: Callable[..., Any], on_done: Callable[[Any], None] | None = None,
               on_error: Callable[[BaseException], None] | None = None, *, wants_cancel: bool = False) -> TaskHandle:
        self._next += 1
        handle = TaskHandle(self._next)
        self._waiting[handle.id] = (handle, on_done, on_error)
        self._pool.start(_Job(self, handle, fn, wants_cancel))
        return handle

    def _deliver(self, task_id: int, value: Any, error: Any) -> None:
        entry = self._waiting.pop(task_id, None)
        if entry is None:
            return
        handle, on_done, on_error = entry
        handle.finished = True
        if handle.cancel_flag.is_set():
            return
        try:
            if error is not None:
                if on_error is not None:
                    on_error(error)
                else:
                    log.error("background task failed with no error handler: %r", error)
            elif on_done is not None:
                on_done(value)
        except Exception:
            log.exception("a background-task callback failed")

    @property
    def pending(self) -> int:
        return len(self._waiting)

    def wait(self, timeout_ms: int = 5000) -> bool:
        return self._pool.waitForDone(timeout_ms)
