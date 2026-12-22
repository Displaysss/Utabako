from __future__ import annotations

import json
import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QConicalGradient, QIcon, QImage, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QButtonGroup, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSlider,
                               QStackedWidget, QVBoxLayout, QWidget)

from app.core import paths

SIZE, RING = 260, 22
HISTORY_MAX = 16


def load_history() -> list[str]:
    try:
        items = json.loads((paths.data_dir() / "color_history.json").read_text(encoding="utf-8"))
        return [c for c in items if isinstance(c, str) and QColor.isValidColorName(c)][:HISTORY_MAX]
    except (OSError, ValueError, TypeError):
        return []


def remember_color(color: str) -> None:
    items = [color, *(c for c in load_history() if c != color)][:HISTORY_MAX]
    try:
        (paths.data_dir() / "color_history.json").write_text(json.dumps(items), encoding="utf-8")
    except OSError:
        pass


class Sliders(QWidget):

    changed = Signal(QColor)

    def __init__(self, color: QColor) -> None:
        super().__init__()
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setVerticalSpacing(20)
        self.rows = []
        for i, name in enumerate(("Red", "Green", "Blue")):
            slider, value = QSlider(Qt.Orientation.Horizontal), QLabel()
            slider.setRange(0, 255)
            slider.setAccessibleName(name)
            value.setFixedWidth(30)
            grid.addWidget(QLabel(name), i, 0)
            grid.addWidget(slider, i, 1)
            grid.addWidget(value, i, 2)
            slider.valueChanged.connect(self._moved)
            self.rows.append((slider, value))
        grid.setRowStretch(3, 1)
        self.set_color(color)

    def set_color(self, color: QColor) -> None:
        for (slider, value), n in zip(self.rows, (color.red(), color.green(), color.blue())):
            slider.blockSignals(True)
            slider.setValue(n)
            slider.blockSignals(False)
            value.setText(str(n))

    def _moved(self) -> None:
        color = QColor(*(s.value() for s, _ in self.rows))
        self.set_color(color)
        self.changed.emit(color)


class ColorWheel(QWidget):

    changed = Signal(QColor)

    def __init__(self, color: QColor, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(SIZE, SIZE)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Colour wheel")
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._c = QPointF(SIZE / 2, SIZE / 2)
        self._outer = SIZE / 2 - 2
        self._inner = self._outer - RING
        self._drag = ""
        self._cache: tuple[float, QImage] | None = None
        self.h = self.s = self.v = 0.0
        self.set_color(color)

    def set_color(self, color: QColor) -> None:
        h, self.s, self.v, _ = color.getHsvF()
        if h >= 0:
            self.h = h
        self.update()

    def color(self) -> QColor:
        return QColor.fromHsvF(self.h, self.s, self.v)

    def _corners(self) -> tuple[QPointF, QPointF, QPointF]:
        r = self._inner - 6
        a = self.h * 2 * math.pi
        return tuple(QPointF(self._c.x() + r * math.cos(a + k), self._c.y() - r * math.sin(a + k))
                     for k in (0, 2 * math.pi / 3, 4 * math.pi / 3))

    def _weights(self, p: QPointF) -> tuple[float, float, float]:
        a, b, c = self._corners()
        d = (b.y() - c.y()) * (a.x() - c.x()) + (c.x() - b.x()) * (a.y() - c.y())
        wa = ((b.y() - c.y()) * (p.x() - c.x()) + (c.x() - b.x()) * (p.y() - c.y())) / d
        wb = ((c.y() - a.y()) * (p.x() - c.x()) + (a.x() - c.x()) * (p.y() - c.y())) / d
        return wa, wb, 1 - wa - wb

    def _triangle(self, ratio: float) -> QImage:
        if self._cache and self._cache[0] == self.h:
            return self._cache[1]
        n = int(SIZE * ratio)
        img = QImage(n, n, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(0)
        pure = QColor.fromHsvF(self.h, 1, 1)
        a, b, c = self._corners()
        xs, ys = [p.x() for p in (a, b, c)], [p.y() for p in (a, b, c)]
        for y in range(int(min(ys) * ratio), int(max(ys) * ratio) + 1):
            for x in range(int(min(xs) * ratio), int(max(xs) * ratio) + 1):
                wa, wb, wc = self._weights(QPointF(x / ratio, y / ratio))
                if min(wa, wb, wc) >= -0.01:
                    wa, wb = max(wa, 0), max(wb, 0)
                    img.setPixelColor(x, y, QColor(*(min(255, int(wa * p + wb * 255))
                                                     for p in (pure.red(), pure.green(), pure.blue()))))
        img.setDevicePixelRatio(ratio)
        self._cache = (self.h, img)
        return img

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        grad = QConicalGradient(self._c, 0)
        for i in range(13):
            grad.setColorAt(i / 12, QColor.fromHsvF((i / 12) % 1.0, 1, 1))
        ring = QPainterPath()
        ring.addEllipse(self._c, self._outer, self._outer)
        ring.addEllipse(self._c, self._inner, self._inner)
        p.fillPath(ring, grad)
        p.drawImage(0, 0, self._triangle(self.devicePixelRatioF()))
        a, b, c = self._corners()
        edge = QPainterPath(a)
        edge.lineTo(b)
        edge.lineTo(c)
        edge.closeSubpath()
        p.setPen(QPen(self.color() if not self.hasFocus() else self.palette().color(QPalette.ColorRole.WindowText), 1.2))
        p.drawPath(edge)
        wa = self.s * self.v
        wb, wc = self.v - wa, 1 - self.v
        dot = a * wa + b * wb + c * wc
        angle = self.h * 2 * math.pi
        mid = (self._outer + self._inner) / 2
        knob = self._c + QPointF(mid * math.cos(angle), -mid * math.sin(angle))
        for point, radius in ((knob, RING / 2 + 1), (dot, 7)):
            p.setPen(QPen(QColor(0, 0, 0, 110), 4))
            p.drawEllipse(point, radius, radius)
            p.setPen(QPen(QColor("#ffffff"), 2.4))
            p.drawEllipse(point, radius, radius)

    def _pick(self, pos: QPointF) -> None:
        if self._drag == "ring":
            d = pos - self._c
            self.h = (math.atan2(-d.y(), d.x()) / (2 * math.pi)) % 1.0
        else:
            w = [max(0.0, x) for x in self._weights(pos)]
            total = sum(w)
            wa, wb = w[0] / total, w[1] / total
            self.v = min(1.0, wa + wb)
            self.s = min(1.0, wa / self.v) if self.v > 0 else 0.0
        self._emit()

    def _emit(self) -> None:
        self.update()
        self.changed.emit(self.color())

    def mousePressEvent(self, event) -> None:
        d = event.position() - self._c
        dist = math.hypot(d.x(), d.y())
        self._drag = "ring" if dist >= self._inner else "triangle"
        if dist <= self._outer + 4:
            self._pick(event.position())
        else:
            self._drag = ""

    def mouseMoveEvent(self, event) -> None:
        if self._drag:
            self._pick(event.position())

    def mouseReleaseEvent(self, event) -> None:
        self._drag = ""

    def keyPressEvent(self, event) -> None:
        key, shift = event.key(), bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        step = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1, Qt.Key.Key_Down: -1, Qt.Key.Key_Up: 1}.get(key)
        if step is None:
            super().keyPressEvent(event)
            return
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.v = min(1.0, max(0.0, self.v + step * 0.02))
        elif shift:
            self.s = min(1.0, max(0.0, self.s + step * 0.02))
        else:
            self.h = (self.h + step / 180) % 1.0
        self._emit()


class ColorPicker(QDialog):

    def __init__(self, initial: QColor, parent: QWidget | None = None, title: str = "Accent colour") -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setObjectName("colorPicker")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.initial = QColor(initial)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(16)
        heading = QLabel(title)
        heading.setObjectName("sectionTitle")
        lay.addWidget(heading)
        switch = QFrame()
        switch.setObjectName("segmented")
        tabs = QHBoxLayout(switch)
        tabs.setContentsMargins(4, 4, 4, 4)
        self.wheel, self.sliders = ColorWheel(self.initial), Sliders(self.initial)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.wheel)
        self.stack.addWidget(self.sliders)
        self.modes = QButtonGroup(self)
        for i, name in enumerate(("Wheel", "Sliders")):
            tab = QPushButton(name)
            tab.setCheckable(True)
            tab.setProperty("segment", True)
            tab.setAutoDefault(False)
            self.modes.addButton(tab, i)
            tabs.addWidget(tab, 1)
        self.modes.button(0).setChecked(True)
        self.modes.idClicked.connect(self._mode)
        lay.addWidget(switch)
        lay.addWidget(self.stack, 0, Qt.AlignmentFlag.AlignHCenter)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.preview = _Preview(self.initial)
        self.hex = QLineEdit(self.initial.name())
        self.hex.setAccessibleName("Hex colour code")
        self.hex.setMaxLength(7)
        row.addWidget(self.preview)
        row.addWidget(self.hex, 1)
        lay.addLayout(row)
        history = load_history()
        if history:
            lay.addWidget(QLabel("Recent"))
            grid = QGridLayout()
            grid.setSpacing(8)
            for i, value in enumerate(history):
                dot = QPushButton()
                dot.setFixedSize(26, 26)
                dot.setAutoDefault(False)
                dot.setToolTip(value)
                dot.setAccessibleName(f"Recent colour {value}")
                pix = QImage(26, 26, QImage.Format.Format_ARGB32_Premultiplied)
                pix.fill(0)
                p = QPainter(pix)
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(value))
                p.drawEllipse(0, 0, 26, 26)
                p.end()
                dot.setIcon(QIcon(QPixmap.fromImage(pix)))
                dot.setIconSize(QSize(26, 26))
                dot.setProperty("swatchDot", True)
                dot.clicked.connect(lambda _c=False, v=value: self._choose(QColor(v)))
                grid.addWidget(dot, i // 8, i % 8)
            lay.addLayout(grid)
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        cancel, apply = QPushButton("Cancel"), QPushButton("Apply")
        cancel.setProperty("variant", "secondary")
        apply.setProperty("variant", "primary")
        cancel.clicked.connect(self.reject)
        apply.clicked.connect(self.accept)
        apply.setDefault(True)
        buttons.addWidget(cancel, 1)
        buttons.addWidget(apply, 1)
        lay.addLayout(buttons)
        self.wheel.changed.connect(self._show)
        self.sliders.changed.connect(self._choose)
        self.stack.setFixedSize(SIZE, SIZE)
        self.hex.textEdited.connect(self._typed)

    def color(self) -> QColor:
        return QColor(self.preview.new)

    def _mode(self, index: int) -> None:
        if index == 0:
            self.wheel.set_color(self.color())
        else:
            self.sliders.set_color(self.color())
        self.stack.setCurrentIndex(index)

    def _choose(self, color: QColor) -> None:
        self.wheel.set_color(color)
        self.sliders.set_color(color)
        self._show(color)

    def accept(self) -> None:
        remember_color(self.color().name())
        super().accept()

    def _show(self, color: QColor) -> None:
        self.hex.setText(color.name())
        self.preview.set_color(color)

    def _typed(self, text: str) -> None:
        text = "#" + text.strip().lstrip("#")
        if len(text) == 7 and QColor.isValidColorName(text):
            self.wheel.set_color(QColor(text))
            self.sliders.set_color(QColor(text))
            self.preview.set_color(QColor(text))

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fill = self.palette().color(QPalette.ColorRole.Window)
        fill.setAlphaF(0.88)
        p.setBrush(fill)
        p.setPen(QPen(self.palette().color(QPalette.ColorRole.Mid), 1))
        radius = getattr(QApplication.instance(), "_radius", 18)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.windowHandle():
            self.windowHandle().startSystemMove()

    @classmethod
    def get_color(cls, initial: QColor, parent: QWidget | None = None, title: str = "Accent colour") -> QColor:
        dialog = cls(initial, parent, title)
        return dialog.color() if dialog.exec() == QDialog.DialogCode.Accepted else QColor()


class _Preview(QWidget):

    def __init__(self, color: QColor) -> None:
        super().__init__()
        self.old, self.new = QColor(color), QColor(color)
        self.setFixedSize(84, 38)
        self.setAccessibleName("Previous and new colour")

    def set_color(self, color: QColor) -> None:
        self.new = QColor(color)
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), 12, 12)
        p.setClipPath(clip)
        p.fillRect(0, 0, 42, 38, self.old)
        p.fillRect(42, 0, 42, 38, self.new)
