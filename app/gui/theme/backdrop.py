from __future__ import annotations

import logging

from PySide6.QtCore import QObject, QTimer
from PySide6.QtGui import QColor, QPixmap

from app.core import paths
from app.core.themefile import page_pictures
from app.core.service import CoreService
from app.gui.tasks import TaskRunner
from app.gui.theme import appearance
from app.gui.theme import background as bg
from app.gui.theme.color import parse
from app.gui.widgets import BackgroundRoot

log = logging.getLogger(__name__)


class Backdrop(QObject):
    def __init__(self, root: BackgroundRoot, service: CoreService, tasks: TaskRunner, mode: str, *, folder=None, settle_ms: int = 250,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.root, self.service, self.tasks = root, service, tasks
        self.mode = mode
        self.page = ""
        self.cache = bg.BackgroundCache(folder or paths.backgrounds_dir())
        self.shown: tuple | None = None
        self._wanted: tuple | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(settle_ms)
        self._timer.timeout.connect(self.refresh)
        root.resized.connect(self._timer.start)

    def spec(self) -> bg.BackgroundSpec:
        s = self.service.settings
        glows = appearance.glows_of(s.background_glows) or ()
        image = page_pictures(s.page_backgrounds).get(self.page) or s.background_image
        return bg.BackgroundSpec(self.mode, image, s.background_blur, s.background_dim, glows).normalized()

    def set_page(self, page: str) -> None:
        self.page = page
        self.refresh()

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.root.set_background(self.root.pixmap, QColor(*parse(bg._WINDOW[mode]).rgb))
        self.refresh()

    def refresh(self) -> None:
        self._timer.stop()
        spec = self.spec()
        size = (max(1, self.root.width()), max(1, self.root.height()))
        key = (spec, bg.bucket(*size))
        if key == self.shown or key == self._wanted:
            return
        self._wanted = key
        cache = self.cache
        self.tasks.submit(lambda: cache.ensure(spec, size), lambda path, k=key: self._done(k, path), lambda exc, k=key: self._failed(k, exc))

    def _done(self, key: tuple, path) -> None:
        if key != self._wanted:
            return
        self._wanted = None
        spec = key[0]
        if path is None and spec.image:
            log.warning("background picture %s cannot be used; the gradient is shown", spec.image)
            self.cache_fallback(spec)
            return
        pixmap = QPixmap(str(path)) if path else None
        self.root.set_background(pixmap, QColor(*parse(bg._WINDOW[spec.mode]).rgb))
        self.shown = key

    def cache_fallback(self, spec: bg.BackgroundSpec) -> None:
        plain = bg.BackgroundSpec(spec.mode, glows=spec.glows)
        size = (max(1, self.root.width()), max(1, self.root.height()))
        key = (plain, bg.bucket(*size))
        self._wanted = key
        cache = self.cache
        self.tasks.submit(lambda: cache.ensure(plain, size), lambda path, k=key: self._done(k, path), lambda exc, k=key: self._failed(k, exc))

    def _failed(self, key: tuple, exc: BaseException) -> None:
        log.warning("background could not be made: %s", exc)
        if key == self._wanted:
            self._wanted = None
