from __future__ import annotations

import datetime as dt
import logging
from typing import Callable

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

from PySide6.QtWidgets import QMenu
from app.core.service import CoreService
from app.gui.theme import appearance, engine, tokens
from app.gui.theme.color import Color

log = logging.getLogger(__name__)


def qcolor(color: Color) -> QColor:
    return QColor(color.r, color.g, color.b, round(color.a * 255))


class _RoundMenus(QObject):

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.Polish and isinstance(obj, QMenu):
            obj.setWindowFlags(obj.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
            obj.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        return False


class ThemeManager(QObject):

    theme_changed = Signal(str)

    def __init__(self, app: QApplication, service: CoreService, parent: QObject | None = None, *,
                 now: Callable[[], dt.datetime] | None = None) -> None:
        super().__init__(parent)
        self.app = app
        if not hasattr(app, "_round_menus"):
            app._round_menus = _RoundMenus(app)
            app.installEventFilter(app._round_menus)
        self.service = service
        self._now = now or dt.datetime.now
        self._auto_timer = QTimer(self)
        self._auto_timer.setSingleShot(True)
        self._auto_timer.timeout.connect(self._auto_tick)
        self.theme: tokens.Theme | None = None
        self.sheet = ""
        self._mode = ""
        self._applying = False
        self._families: set[str] | None = None
        signal = getattr(app.styleHints(), "colorSchemeChanged", None)
        if signal is not None:
            signal.connect(self._system_scheme_changed)

    @property
    def setting(self) -> str:
        return self.service.settings.theme

    @property
    def current_mode(self) -> str:
        if self._mode:
            return self._mode
        if self.setting == "auto":
            return self._auto_mode()
        return self.setting if self.setting in tokens.MODES else "dark"

    def _auto_mode(self) -> str:
        st = self.service.settings
        return appearance.mode_at(self._now(), st.auto_light_from, st.auto_dark_from)

    def _set_scheme(self, mode: str | None) -> None:
        hints = self.app.styleHints()
        setter = getattr(hints, "setColorScheme", None)
        if setter is None:
            return
        scheme = {"dark": Qt.ColorScheme.Dark, "light": Qt.ColorScheme.Light}.get(mode or "", Qt.ColorScheme.Unknown)
        setter(scheme)

    def _system_mode(self) -> str:
        getter = getattr(self.app.styleHints(), "colorScheme", None)
        if getter is not None and getter() == Qt.ColorScheme.Light:
            return "light"
        return "dark"

    def resolve_mode(self) -> str:
        if self.setting in tokens.MODES:
            return self.setting
        if self.setting == "auto":
            return self._auto_mode()
        self._set_scheme(None)
        return self._system_mode()

    def apply(self, *, force: bool = False, mode: str | None = None) -> bool:
        if self._applying:
            return False
        self._applying = True
        try:
            self._arm_auto_timer()
            mode = mode if mode in tokens.MODES else self.resolve_mode()
            if self.setting != "system":
                self._set_scheme(mode)
            theme = tokens.build_theme(appearance.spec_from_settings(self.service.settings, mode), installed_fonts=self.installed_families())
            sheet = engine.stylesheet(theme)
            if not force and sheet == self.sheet and mode == self._mode and theme.families == (self.theme.families if self.theme else ()):
                return False
            self.app.setPalette(self._palette(theme))
            self.app.setFont(self._font(theme))
            self.app._radius = self.service.settings.corner_radius
            self.app.setStyleSheet(sheet)
            self.theme, self.sheet, self._mode = theme, sheet, mode
        except Exception:
            log.exception("could not apply the theme; the plain look stays")
            return False
        finally:
            self._applying = False
        self.theme_changed.emit(mode)
        return True

    def refresh(self) -> bool:
        return self.apply()

    def set_mode(self, mode: str) -> None:
        if mode not in tokens.MODES:
            raise ValueError(f"mode must be one of {', '.join(tokens.MODES)}, got {mode!r}")
        self.service.update_settings(theme=mode)
        self.apply()

    def _arm_auto_timer(self) -> None:
        self._auto_timer.stop()
        if self.setting != "auto":
            return
        st = self.service.settings
        seconds = appearance.seconds_until_switch(self._now(), st.auto_light_from, st.auto_dark_from)
        if seconds is not None:
            self._auto_timer.start(int(seconds * 1000) + 1000)

    def _auto_tick(self) -> None:
        if self.setting == "auto":
            self.apply()

    def _system_scheme_changed(self, *_args) -> None:
        if self.setting == "system":
            self.apply()

    def installed_families(self) -> set[str]:
        if self._families is None:
            self._families = set(QFontDatabase.families())
        return self._families

    @staticmethod
    def _palette(theme: tokens.Theme) -> QPalette:
        palette = QPalette(qcolor(theme.palette["Button"]))
        for name, color in theme.palette.items():
            palette.setColor(getattr(QPalette.ColorRole, name), qcolor(color))
        for name, color in theme.palette_disabled.items():
            palette.setColor(QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, name), qcolor(color))
        return palette

    @staticmethod
    def _font(theme: tokens.Theme) -> QFont:
        font = QFont()
        if theme.families:
            font.setFamilies(list(theme.families))
        font.setPixelSize(theme.base_px)
        return font
