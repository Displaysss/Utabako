from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget

from app.core.peaks import PER_SECOND

PX_PER_SECOND = 80


class Waveform(QWidget):
    moved = Signal(int, int)
    picked = Signal(int)
    seek = Signal(int)

    def __init__(self, times: list[int], parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(110)
        self.setAccessibleName("Waveform with line markers")
        self.times, self.peaks, self.position, self.selected = times, b"", 0, -1
        self._drag, self._left = -1, 0

    def x_of(self, ms: int) -> int:
        return (ms - self._left) * PX_PER_SECOND // 1000

    def ms_of(self, x: float) -> int:
        return max(0, self._left + int(x * 1000 / PX_PER_SECOND))

    def set_position(self, ms: int) -> None:
        self.position = ms
        if self._drag < 0:
            self._left = max(0, ms - self.width() * 500 // PX_PER_SECOND)
        self.update()

    def paintEvent(self, _event) -> None:
        p, mid = QPainter(self), self.height() // 2
        base, accent = self.palette().text().color(), self.palette().highlight().color()
        faint = QColor(base)
        faint.setAlpha(90)
        p.setPen(faint)
        for x in range(self.width()):
            i = self.ms_of(x) * PER_SECOND // 1000
            h = self.peaks[i] * mid // 255 if i < len(self.peaks) else 0
            p.drawLine(x, mid - h, x, mid + h)
        for n, ms in enumerate(self.times):
            x = self.x_of(ms)
            if 0 <= x < self.width():
                p.fillRect(x - 1, 0, 3 if n == self.selected else 2, self.height(), accent)
                p.setPen(base)
                p.drawText(x + 4, 14, str(n + 1))
        p.fillRect(self.x_of(self.position), 0, 1, self.height(), base)

    def mousePressEvent(self, event) -> None:
        x = event.position().x()
        near = [(abs(self.x_of(ms) - x), n) for n, ms in enumerate(self.times)]
        near = [c for c in near if c[0] <= 6]
        if near:
            self._drag = min(near)[1]
            self.picked.emit(self._drag)
        else:
            self.seek.emit(self.ms_of(x))

    def mouseMoveEvent(self, event) -> None:
        if self._drag >= 0:
            self.moved.emit(self._drag, self.ms_of(event.position().x()))

    def mouseReleaseEvent(self, _event) -> None:
        self._drag = -1
