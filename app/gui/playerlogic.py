from __future__ import annotations

RESTART_AFTER_MS = 3000


class PlayList:
    def __init__(self, paths: list[str] | None = None, index: int = 0) -> None:
        self.paths = list(paths or [])
        self.index = index if 0 <= index < len(self.paths) else 0

    @property
    def current(self) -> str | None:
        return self.paths[self.index] if self.paths else None

    def step(self, by: int) -> bool:
        if not 0 <= self.index + by < len(self.paths):
            return False
        self.index += by
        return True

    def back(self, position_ms: int) -> None:
        if position_ms <= RESTART_AFTER_MS:
            self.step(-1)
