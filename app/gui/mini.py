from __future__ import annotations

import io
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QEasingCurve, QPointF, QRect, QRectF, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QConicalGradient, QFont, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QAbstractButton, QWidget

from app.core.tagger.files import handler_for
from app.gui.minilogic import PRESETS, SIZE_NAMES, blend, lyric_for
from app.gui.theme import tokens
from app.gui.theme.albumcolor import accent_candidates
from app.gui.theme.manager import qcolor


def _path(*shapes) -> QPainterPath:
    path = QPainterPath()
    for points in shapes:
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)
        path.closeSubpath()
    return path


def _box(x, y, w, h):
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]


ICONS = {
    "previous": _path(_box(6, 5, 2, 14), [(19, 5), (19, 19), (9, 12)]),
    "next": _path(_box(16, 5, 2, 14), [(5, 5), (15, 12), (5, 19)]),
    "play": _path([(8, 5), (19, 12), (8, 19)]),
    "pause": _path(_box(7, 5, 3.5, 14), _box(13.5, 5, 3.5, 14)),
    "resize": _path([(14, 4), (20, 4), (20, 10), (18, 8), (13.5, 12.5), (11.5, 10.5), (16, 6)],
                    [(10, 20), (4, 20), (4, 14), (6, 16), (10.5, 11.5), (12.5, 13.5), (8, 18)]),
    "full": _path(_box(4, 5, 16, 2), _box(4, 17, 16, 2), _box(4, 5, 2, 14), _box(18, 5, 2, 14), _box(8, 9, 8, 6)),
}


class IconButton(QAbstractButton):
    def __init__(self, icon: str, name: str, parent: "MiniPlayer", *, primary: bool = False) -> None:
        super().__init__(parent)
        self.icon_name, self.primary, self.owner = icon, primary, parent
        self.setAccessibleName(name)
        self.setToolTip(name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def paintEvent(self, _event) -> None:
        colors = self.owner.colors()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        circle = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.primary:
            fill = "accent_pressed" if self.isDown() else "accent_hover" if self.underMouse() else "accent"
            painter.setBrush(qcolor(colors[fill]))
            painter.drawEllipse(circle)
        elif self.underMouse() or self.isDown():
            painter.setBrush(qcolor(colors["control_pressed" if self.isDown() else "control_hover"]))
            painter.drawEllipse(circle)
        if self.hasFocus():
            painter.setPen(QPen(qcolor(colors["text" if self.primary else "accent"]), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(circle)
            painter.setPen(Qt.PenStyle.NoPen)
        painter.translate(self.width() / 2 - 10, self.height() / 2 - 10)
        painter.scale(20 / 24, 20 / 24)
        painter.fillPath(ICONS[self.icon_name], qcolor(colors["accent_text" if self.primary else "text"]))


class MiniPlayer(QWidget):
    restore = Signal()

    def __init__(self, player, theme=None, motion_enabled: Callable[[], bool] = lambda: True,
                 background: Callable[[], QPixmap | None] = lambda: None, parent: QWidget | None = None) -> None:
        flags = Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        super().__init__(parent, flags)
        self.player, self.theme = player, theme
        self.motion_enabled, self.background = motion_enabled, background
        self.setWindowTitle("Utabako mini player")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.size_index = 1
        self.state = PRESETS[self.size_index]
        self.song = ("Nothing playing", "")
        self.art = QPixmap()
        self.glow: QColor | None = None
        self.coming: list[tuple[str, QPixmap]] = []
        self.lyric = ("", "", "")
        self.position = 0
        self._art_data = None
        self._tags: dict[str, tuple[str, QPixmap]] = {}

        self.previous_button = IconButton("previous", "Previous", self)
        self.play_button = IconButton("play", "Play", self, primary=True)
        self.next_button = IconButton("next", "Next", self)
        self.size_button = IconButton("resize", "Change size", self)
        self.full_button = IconButton("full", "Full window", self)
        self.previous_button.clicked.connect(lambda: player.previous_button.click())
        self.play_button.clicked.connect(lambda: player.play_button.click())
        self.next_button.clicked.connect(lambda: player.next_button.click())
        self.size_button.clicked.connect(self.cycle_size)
        self.full_button.clicked.connect(self.restore.emit)

        self.animation = QVariantAnimation(self)
        self.animation.setDuration(450)
        curve = QEasingCurve(QEasingCurve.Type.OutBack)
        curve.setOvershoot(1.0)
        self.animation.setEasingCurve(curve)
        self.animation.setStartValue(0.0)
        self.animation.setEndValue(1.0)
        self.animation.valueChanged.connect(self._step)
        self._from = self.state

        player.changed.connect(self.refresh)
        player.moved.connect(self._moved)
        if theme is not None:
            theme.theme_changed.connect(lambda _mode: self._repaint_all())
        self._apply(self.state)

    def _theme(self) -> tokens.Theme:
        return (self.theme.theme if self.theme is not None else None) or tokens.build_theme()

    def colors(self) -> dict:
        return self._theme().colors

    def cycle_size(self) -> None:
        self.set_size((self.size_index + 1) % len(SIZE_NAMES))

    def set_size(self, index: int) -> None:
        self.animation.stop()
        self._from, self.size_index = self.state, index
        if self.isVisible() and self.motion_enabled():
            self.animation.start()
        else:
            self._apply(PRESETS[index])

    def _step(self, t: float) -> None:
        self._apply(blend(self._from, PRESETS[self.size_index], t))

    def _apply(self, state: dict) -> None:
        right, top = self.x() + self.width(), self.y()
        self.state = state
        width, height = (round(v) for v in state["window"])
        self.setFixedSize(width, height)
        if self.isVisible():
            x = right - width
            screen = self.screen()
            if screen is not None:
                area = screen.availableGeometry()
                x = max(area.left(), min(x, area.right() + 1 - width))
                top = max(area.top(), min(top, area.bottom() + 1 - height))
            self.move(x, top)
        x, y, w, h = state["controls"]
        self.previous_button.setGeometry(round(x), round(y + 2), 44, 44)
        self.play_button.setGeometry(round(x + 50), round(y), 48, 48)
        self.next_button.setGeometry(round(x + 104), round(y + 2), 44, 44)
        self.size_button.setGeometry(*(round(v) for v in state["resize"]))
        self.full_button.setGeometry(*(round(v) for v in state["full"]))
        self.update()

    def _repaint_all(self) -> None:
        self.update()
        for button in self.findChildren(IconButton):
            button.update()

    def _describe(self, path: str) -> tuple[str, QPixmap]:
        if path not in self._tags:
            title, pixmap = Path(path).stem, QPixmap()
            try:
                tags = handler_for(path).read(path)
                title = tags.title or title
                if tags.cover and pixmap.loadFromData(tags.cover.data):
                    pixmap = pixmap.scaled(48, 48, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                           Qt.TransformationMode.SmoothTransformation)
            except Exception:
                pass
            self._tags[path] = (title, pixmap)
        return self._tags[path]

    def refresh(self) -> None:
        source = self.player
        playlist = source.playlist
        if playlist.current:
            self.song, self.art = source.song, source.art
            if source.art_data != self._art_data:
                self._art_data, self.glow = source.art_data, None
                if source.art_data:
                    try:
                        found = accent_candidates(io.BytesIO(source.art_data), 1)
                        self.glow = QColor(found[0]) if found else None
                    except Exception:
                        pass
        self.coming = [self._describe(p) for p in playlist.paths[playlist.index + 1:playlist.index + 3]]
        playing = source.play_button.text() == "Pause"
        self.play_button.icon_name = "pause" if playing else "play"
        self.play_button.setAccessibleName("Pause" if playing else "Play")
        self.play_button.setToolTip(self.play_button.accessibleName())
        self.lyric = lyric_for(source.lines, self.position) if playlist.current else ("", "", "")
        self.setAccessibleDescription(" - ".join(x for x in self.song if x))
        self._repaint_all()

    def _moved(self, ms: int, duration: int) -> None:
        self.position = ms
        self._duration = duration
        self.lyric = lyric_for(self.player.lines, ms)
        if self.isVisible():
            self.update()

    _duration = 0

    def paintEvent(self, _event) -> None:
        theme = self._theme()
        colors, state = theme.colors, self.state
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self._paint_glass(painter, colors, theme.spec.radius)

        self._paint_disc(painter, QRectF(*state["disc"]), colors)

        text, muted, accent = (qcolor(colors[k]) for k in ("text", "muted", "accent"))
        centre = state["centre"]
        x, y, w, _h = state["names"]
        self._line(painter, x, y, w, 22, self.song[0], 16, text, centre, bold=True)
        self._line(painter, x, y + 22, w, 18, self.song[1], 12, muted, centre)

        original, romaji, translation = self.lyric
        x, y, w, _h = state["lyric"]
        self._line(painter, x, y, w, state["font"] + 10, original, round(state["font"]), text, centre, bold=True)
        more = max(0.0, min(1.0, state["more"]))
        if more:
            painter.setOpacity(more)
            top = y + state["font"] + 12
            for extra, color in ((romaji, accent), (translation, muted)):
                if extra:
                    self._line(painter, x, top, w, 18, extra, 12, color, centre)
                    top += 18
            painter.setOpacity(1.0)

        x, y, w, _h = state["up"]
        if self.coming:
            painter.setPen(QPen(qcolor(colors["line"]), 1))
            painter.drawLine(QPointF(x, y), QPointF(x + w, y))
        for row, ((title, cover), label) in enumerate(zip(self.coming, ("Up next", "Then"))):
            alpha = 1.0 if row == 0 else max(0.0, min(1.0, state["then"]))
            if not alpha:
                continue
            painter.setOpacity(alpha)
            top = y + 5 + row * 30
            thumb = QRectF(x, top, 24, 24)
            self._paint_cover(painter, thumb, cover, 6, colors)
            label_width = 56
            self._line(painter, x + 32, top, label_width, 24, f"{label}:", 12, muted, 0.0)
            self._line(painter, x + 32 + label_width, top, w - 32 - label_width, 24, title, 12, text, 0.0)
        painter.setOpacity(1.0)

    def _paint_glass(self, painter: QPainter, colors: dict, radius: int) -> None:
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        shape = QPainterPath()
        shape.addRoundedRect(rect, radius, radius)
        painter.save()
        painter.setClipPath(shape)
        painter.fillRect(self.rect(), qcolor(colors["window"]))
        picture = self.background()
        if picture is not None and not picture.isNull():
            scale = max(self.width() / picture.width(), self.height() / picture.height())
            w, h = picture.width() * scale, picture.height() * scale
            painter.drawPixmap(QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h), picture, QRectF(picture.rect()))
        accent = qcolor(colors["accent"])
        for colour, centre in ((self.glow or accent, QPointF(0, 0)), (accent, QPointF(self.width(), self.height()))):
            gradient = QRadialGradient(centre, max(self.width(), self.height()) * 0.75)
            inner, outer = QColor(colour), QColor(colour)
            inner.setAlpha(110)
            outer.setAlpha(0)
            gradient.setColorAt(0, inner)
            gradient.setColorAt(1, outer)
            painter.fillRect(self.rect(), gradient)
        painter.fillRect(self.rect(), qcolor(colors["panel"]))
        painter.restore()
        painter.setPen(QPen(qcolor(colors["panel_border"]), 1))
        painter.drawPath(shape)

    def _paint_disc(self, painter: QPainter, disc: QRectF, colors: dict) -> None:
        share = min(1.0, self.position / self._duration) if self._duration else 0.0
        ring = QConicalGradient(disc.center(), 90)
        accent, rest = qcolor(colors["accent"]), qcolor(colors["track"])
        ring.setColorAt(0, rest)
        ring.setColorAt(max(0.0, 1 - share - 0.001), rest)
        ring.setColorAt(1 - share, accent)
        ring.setColorAt(1, accent)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(ring if share else rest)
        painter.drawEllipse(disc)
        gap = disc.width() * 0.05
        inner = disc.adjusted(gap, gap, -gap, -gap)
        painter.setBrush(qcolor(colors["panel_solid"]))
        painter.drawEllipse(inner)
        self._paint_cover(painter, inner, self.art, inner.width() / 2, colors)

    def _paint_cover(self, painter: QPainter, rect: QRectF, pixmap: QPixmap, radius: float, colors: dict) -> None:
        shape = QPainterPath()
        shape.addRoundedRect(rect, radius, radius)
        painter.save()
        painter.setClipPath(shape)
        if pixmap.isNull():
            painter.fillRect(rect, qcolor(colors["accent_soft"]))
        else:
            side = min(pixmap.width(), pixmap.height())
            crop = QRect((pixmap.width() - side) // 2, (pixmap.height() - side) // 2, side, side)
            painter.drawPixmap(rect, pixmap, QRectF(crop))
        painter.restore()

    def _line(self, painter: QPainter, x, y, w, h, text: str, px: int, color: QColor, centre: float, *, bold=False) -> None:
        font = QFont(self.font())
        font.setPixelSize(px)
        font.setBold(bold)
        painter.setFont(font)
        painter.setPen(color)
        metrics = painter.fontMetrics()
        shown = metrics.elidedText(text, Qt.TextElideMode.ElideRight, int(w))
        offset = max(0.0, w - metrics.horizontalAdvance(shown)) / 2 * max(0.0, min(1.0, centre))
        painter.drawText(QRectF(x + offset, y, w - offset, h), Qt.AlignmentFlag.AlignVCenter, shown)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.windowHandle() is not None:
            self.windowHandle().startSystemMove()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.restore.emit()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        event.ignore()
        self.restore.emit()
