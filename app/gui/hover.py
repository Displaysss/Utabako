from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QEasingCurve, QEvent, QObject, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import QApplication, QAbstractButton, QPushButton, QToolButton, QWidget

from app.gui import motion
from app.gui.motion import target_level, veil_alpha
from app.gui.widgets import SwatchButton

SKIP_NAMES = frozenset({"queueSummary"})
_MARK = "_utabako_hover_fx"


def wants_hover_fx(button: QAbstractButton) -> bool:
    if not isinstance(button, (QPushButton, QToolButton)) or isinstance(button, SwatchButton):
        return False
    if button.property("variant") == "primary" or button.objectName() in SKIP_NAMES:
        return False
    return getattr(button, _MARK, None) is None


class _Veil(QWidget):
    def __init__(self, button: QAbstractButton) -> None:
        super().__init__(button)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.level = 0.0
        self._button = button

    def radius(self) -> float:
        b = self._button
        scale = getattr(QApplication.instance(), "_radius", 18) / 18
        if b.property("chip") is True:
            return self.height() / 2 * min(1.0, scale)
        if b.property("segment") is True:
            return 9.0 * scale
        glass = b.property("variant") == "secondary" or b.objectName() == "queueSummary"
        return min(self.height() / 2, (16.0 if glass else 12.0) * scale)

    def paintEvent(self, _event) -> None:
        alpha = veil_alpha(self.level)
        if alpha <= 0:
            return
        text = self.palette().color(QPalette.ColorRole.Text)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(text.red(), text.green(), text.blue(), alpha))
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), self.radius(), self.radius())


class HoverFx(QObject):
    def __init__(self, button: QAbstractButton, allowed: Callable[[], bool]) -> None:
        super().__init__(button)
        self.button = button
        self._allowed = allowed
        self._hovered = False
        self._pressed = False
        self._veil = _Veil(button)
        self._veil.setGeometry(button.rect())
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(motion.HOVER_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(lambda v: self._show(float(v)))
        setattr(button, _MARK, self)
        button.installEventFilter(self)

    @property
    def level(self) -> float:
        return self._veil.level

    @property
    def animating(self) -> bool:
        return self._anim.state() == QVariantAnimation.State.Running

    def set_hovered(self, value: bool) -> None:
        self._hovered = value
        if not value:
            self._pressed = False
        self._retarget()

    def set_pressed(self, value: bool) -> None:
        self._pressed = value
        self._retarget()

    def _retarget(self) -> None:
        target = target_level(enabled=self.button.isEnabled(), hovered=self._hovered, pressed=self._pressed)
        self._anim.stop()
        if target == self._veil.level:
            return
        if self._allowed() and self.button.isVisible():
            self._anim.setStartValue(self._veil.level)
            self._anim.setEndValue(target)
            self._anim.start()
        else:
            self._show(target)

    def _show(self, level: float) -> None:
        self._veil.level = level
        self._veil.update()

    def eventFilter(self, obj, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.Enter:
            self.set_hovered(True)
        elif kind == QEvent.Type.Leave:
            self.set_hovered(False)
        elif kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton and self.button.isEnabled():
            self.set_pressed(True)
        elif kind == QEvent.Type.MouseButtonRelease:
            self.set_pressed(False)
        elif kind in (QEvent.Type.Resize, QEvent.Type.Show):
            self._veil.setGeometry(self.button.rect())
            self._veil.raise_()
        elif kind == QEvent.Type.EnabledChange:
            self._retarget()
        return False


def install(button: QAbstractButton, allowed: Callable[[], bool]) -> HoverFx | None:
    return HoverFx(button, allowed) if wants_hover_fx(button) else None


def install_tree(root: QWidget, allowed: Callable[[], bool]) -> int:
    count = 0
    for button in root.findChildren(QAbstractButton):
        if install(button, allowed) is not None:
            count += 1
    return count
