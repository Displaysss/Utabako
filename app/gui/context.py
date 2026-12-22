from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from app.core.service import CoreService
from app.gui.bridge import EventBridge
from app.gui.tasks import TaskRunner

if TYPE_CHECKING:
    from app.gui.theme.manager import ThemeManager


@dataclass
class AppContext:
    service: CoreService
    bridge: EventBridge
    tasks: TaskRunner
    navigate: Callable[[str], None]
    notify: Callable[[str], None]
    play: Callable[[list[str], int], None] = lambda _paths, _index: None
    release_player: Callable[[], None] = lambda: None
    motion_enabled: Callable[[], bool] = lambda: False
    theme: "ThemeManager | None" = None
