from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class JobProgress:
    job_id: int
    stage: str
    percent: float
    message: str = ""


@dataclass(frozen=True)
class JobStateChanged:
    job_id: int
    old: str
    new: str


@dataclass(frozen=True)
class LyricsFound:
    job_id: int
    source: str
    synced: bool


@dataclass(frozen=True)
class ErrorEvent:
    job_id: int | None
    message: str
    detail: str = ""


@dataclass(frozen=True)
class SettingsChanged:
    keys: tuple[str, ...]


class EventBus:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._handlers: list[tuple[type | None, Callable[[Any], None]]] = []

    def subscribe(self, handler: Callable[[Any], None], event_type: type | None = None) -> Callable[[], None]:
        entry = (event_type, handler)
        with self._lock:
            self._handlers.append(entry)

        def unsubscribe() -> None:
            with self._lock:
                if entry in self._handlers:
                    self._handlers.remove(entry)

        return unsubscribe

    def publish(self, event: Any) -> None:
        with self._lock:
            targets = [h for t, h in self._handlers if t is None or isinstance(event, t)]
        for handler in targets:
            try:
                handler(event)
            except Exception:
                log.exception("event handler failed for %s", type(event).__name__)
