from __future__ import annotations

import threading
from typing import Any

from PySide6.QtCore import QObject, QTimer, Qt, Signal

from app.core.events import ErrorEvent, EventBus, JobProgress, JobStateChanged, LyricsFound, SettingsChanged

FLUSH_MS = 60


class EventBridge(QObject):
    job_progress = Signal(object)
    job_state_changed = Signal(object)
    lyrics_found = Signal(object)
    error = Signal(object)
    settings_changed = Signal(object)
    queue_changed = Signal()
    _wake = Signal()

    def __init__(self, bus: EventBus, parent: QObject | None = None, *, flush_ms: int = FLUSH_MS) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._pending: list[list[Any]] = []
        self._progress_slot: dict[int, list[Any]] = {}
        self._armed = False
        self._closed = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(flush_ms)
        self._timer.timeout.connect(self.flush)
        self._wake.connect(self._arm, Qt.ConnectionType.QueuedConnection)
        self._off = bus.subscribe(self._on_event)

    def _on_event(self, event: Any) -> None:
        with self._lock:
            if self._closed:
                return
            if isinstance(event, JobProgress):
                slot = self._progress_slot.get(event.job_id)
                if slot is not None:
                    slot[0] = event
                else:
                    slot = [event]
                    self._pending.append(slot)
                    self._progress_slot[event.job_id] = slot
            else:
                job_id = getattr(event, "job_id", None)
                if job_id is not None:
                    self._progress_slot.pop(job_id, None)
                self._pending.append([event])
            wake = not self._armed
            self._armed = True
        if wake:
            self._wake.emit()

    def _arm(self) -> None:
        if not self._timer.isActive():
            self._timer.start()

    @property
    def timer_active(self) -> bool:
        return self._timer.isActive()

    def flush(self) -> int:
        with self._lock:
            batch = [entry[0] for entry in self._pending]
            self._pending.clear()
            self._progress_slot.clear()
            self._armed = False
        self._timer.stop()
        changed = False
        for event in batch:
            if isinstance(event, JobProgress):
                self.job_progress.emit(event)
            elif isinstance(event, JobStateChanged):
                changed = True
                self.job_state_changed.emit(event)
            elif isinstance(event, LyricsFound):
                self.lyrics_found.emit(event)
            elif isinstance(event, ErrorEvent):
                self.error.emit(event)
            elif isinstance(event, SettingsChanged):
                self.settings_changed.emit(event)
        if changed:
            self.queue_changed.emit()
        return len(batch)

    def close(self) -> None:
        self._off()
        with self._lock:
            self._closed = True
            self._pending.clear()
            self._progress_slot.clear()
        self._timer.stop()
