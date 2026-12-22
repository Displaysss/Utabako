from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QEvent, QObject, QPoint, QPropertyAnimation, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPalette, QPen, QPixmap, QResizeEvent
from PySide6.QtWidgets import (QApplication, QAbstractButton, QButtonGroup, QFrame, QHBoxLayout, QLabel, QLayout, QLayoutItem, QListView, QProgressBar,
                               QPushButton, QSizePolicy, QToolButton, QVBoxLayout, QWidget)

from app.gui import motion
from app.gui.theme.tokens import MODES


ASSETS = Path(__file__).parent / "assets"


class ThemeSwitch(QFrame):

    mode_chosen = Signal(str)

    LABELS = {"dark": "Dark", "light": "Light"}

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("segmented")
        self.setAccessibleName("Theme")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(3)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        for mode in MODES:
            b = QPushButton(self.LABELS[mode])
            b.setCheckable(True)
            b.setProperty("segment", True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            b.setAccessibleName(f"Use {self.LABELS[mode].lower()} theme")
            b.setToolTip(f"Switch to {self.LABELS[mode].lower()} appearance")
            b.clicked.connect(lambda _checked=False, m=mode: self.mode_chosen.emit(m))
            self._group.addButton(b)
            lay.addWidget(b, 1)
            self.buttons[mode] = b

    def set_mode(self, mode: str) -> None:
        button = self.buttons.get(mode)
        if button is not None:
            button.setChecked(True)

    @property
    def mode(self) -> str:
        return next((m for m, b in self.buttons.items() if b.isChecked()), "")


class SidebarFrame(QFrame):

    resized = Signal()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.resized.emit()


class SmoothProgressBar(QProgressBar):

    STEPS_PER_PERCENT = 10

    def __init__(self, *, accessible_name: str = "Progress", allowed: Callable[[], bool] | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._allowed = allowed or (lambda: False)
        self.setRange(0, 100 * self.STEPS_PER_PERCENT)
        self.setValue(0)
        self.setTextVisible(False)
        self.setAccessibleName(accessible_name)
        self._target = 0
        self._anim = QPropertyAnimation(self, b"value", self)
        self._anim.setDuration(motion.PROGRESS_MS)

    @property
    def target_percent(self) -> float:
        return self._target / self.STEPS_PER_PERCENT

    @property
    def animating(self) -> bool:
        return self._anim.state() == QPropertyAnimation.State.Running

    def set_progress(self, percent: float | None) -> None:
        pct = 0.0 if percent is None else max(0.0, min(100.0, float(percent)))
        self._target = round(pct * self.STEPS_PER_PERCENT)
        self.setAccessibleDescription(f"{pct:.0f} percent" if percent is not None else "unknown")
        self._anim.stop()
        if self._target == self.value():
            return
        if self._target > self.value() and self.isVisible() and self._allowed():
            self._anim.setStartValue(self.value())
            self._anim.setEndValue(self._target)
            self._anim.start()
        else:
            self.setValue(self._target)


class MediaArtwork(QLabel):

    def __init__(self, size: int = 64, *, accessible_name: str = "Artwork", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._source: QPixmap | None = None
        self._placeholder = "♪"
        self.setObjectName("mediaArtwork")
        self.setFixedSize(max(24, int(size)), max(24, int(size)))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setAccessibleName(accessible_name)
        self.setProperty("mediaPlaceholder", True)
        self.setText(self._placeholder)

    @property
    def has_artwork(self) -> bool:
        return self._source is not None and not self._source.isNull()

    def set_artwork(self, artwork: QPixmap | str | None) -> None:
        pixmap = artwork if isinstance(artwork, QPixmap) else QPixmap(str(artwork)) if artwork else None
        self._source = pixmap if pixmap is not None and not pixmap.isNull() else None
        if self._source is None:
            self.setProperty("mediaPlaceholder", True)
        else:
            self.setProperty("mediaPlaceholder", False)
        self.setText(self._placeholder if self._source is None else "")
        self._render_artwork()
        self.style().unpolish(self)
        self.style().polish(self)

    def set_placeholder(self, text: str = "♪") -> None:
        self._placeholder = text or "♪"
        if not self.has_artwork:
            self._render_artwork()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._render_artwork()

    def _render_artwork(self) -> None:
        ratio = self.devicePixelRatioF()
        if not self.has_artwork:
            icon = QPixmap(str(ASSETS / "utabako-icon-256.png")) if self._placeholder == "♪" else QPixmap()
            if icon.isNull():
                self.setText(self._placeholder)
                return
            small = icon.scaled(self.size() * ratio, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            small.setDevicePixelRatio(ratio)
            self.setPixmap(small)
            return
        target = self.size() * ratio
        scaled = self._source.scaled(
            target,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        x = max(0, (scaled.width() - target.width()) // 2)
        y = max(0, (scaled.height() - target.height()) // 2)
        cropped = scaled.copy(x, y, target.width(), target.height())
        cropped.setDevicePixelRatio(ratio)
        self.setPixmap(cropped)


class MediaCard(QFrame):

    def __init__(self, title: str = "", artist: str = "", detail: str = "", *,
                 artwork_size: int = 64, motion_allowed: Callable[[], bool] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("mediaCard")
        self.setProperty("panel", True)
        self.setAccessibleName("Media item")
        self.artwork = MediaArtwork(artwork_size, accessible_name="Track artwork")
        self.title_label = QLabel(title)
        self.title_label.setObjectName("mediaTitle")
        self.title_label.setWordWrap(True)
        self.artist_label = QLabel(artist)
        self.artist_label.setObjectName("mediaArtist")
        self.artist_label.setProperty("role", "muted")
        self.artist_label.setWordWrap(True)
        self.detail_label = QLabel(detail)
        self.detail_label.setObjectName("mediaDetail")
        self.detail_label.setProperty("role", "muted")
        self.detail_label.setWordWrap(True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(12)
        layout.addWidget(self.artwork, 0, Qt.AlignmentFlag.AlignVCenter)
        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(3)
        text_layout.addWidget(self.title_label)
        text_layout.addWidget(self.artist_label)
        text_layout.addWidget(self.detail_label)
        self.progress = SmoothProgressBar(accessible_name="Track progress", allowed=motion_allowed)
        self.progress.hide()
        text_layout.addWidget(self.progress)
        layout.addLayout(text_layout, 1)
        self.set_metadata(title, artist, detail)

    def set_metadata(self, title: str, artist: str = "", detail: str = "") -> None:
        self.title_label.setText(title)
        self.artist_label.setText(artist)
        self.detail_label.setText(detail)
        self.artist_label.setVisible(bool(artist))
        self.detail_label.setVisible(bool(detail))
        self.setAccessibleName(" — ".join(part for part in (title, artist, detail) if part) or "Media item")

    def set_artwork(self, artwork: QPixmap | str | None) -> None:
        self.artwork.set_artwork(artwork)

    def set_progress(self, percent: float | None) -> None:
        self.progress.setVisible(percent is not None)
        self.progress.set_progress(percent)


class BackgroundRoot(QWidget):

    resized = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("root")
        self._pixmap: QPixmap | None = None
        self._fill = QColor(0, 0, 0, 0)

    def set_background(self, pixmap: QPixmap | None, fill: QColor | None = None) -> None:
        self._pixmap = pixmap if pixmap is not None and not pixmap.isNull() else None
        if fill is not None:
            self._fill = fill
        self.update()

    @property
    def pixmap(self) -> QPixmap | None:
        return self._pixmap

    @property
    def has_picture(self) -> bool:
        return self._pixmap is not None

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), self._fill)
        if self._pixmap is not None:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawPixmap(self.rect(), self._pixmap)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.resized.emit()


class SwatchButton(QAbstractButton):

    SIZE = 34

    def __init__(self, color: str, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = QColor(color)
        self.setCheckable(True)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip(f"{name}  {color}")
        self.setAccessibleName(name)

    @property
    def color_hex(self) -> str:
        return self._color.name()

    def sizeHint(self):
        return self.size()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        text = self.palette().color(QPalette.ColorRole.Text)
        strong = self.isChecked() or self.hasFocus()
        width = 3.0 if self.isChecked() else 1.0
        ring = QColor(text) if strong else QColor(text.red(), text.green(), text.blue(), 70)
        painter.setPen(QPen(ring, width))
        painter.setBrush(self._color)
        inset = width / 2
        painter.drawEllipse(QRectF(inset, inset, self.width() - width, self.height() - width))


def gradient_icon(start: str, end: str, width: int = 38, height: int = 14) -> QIcon:
    scale = 3
    pixmap = QPixmap(width * scale, height * scale)
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    gradient = QLinearGradient(0, 0, width, 0)
    gradient.setColorAt(0, QColor(start))
    gradient.setColorAt(1, QColor(end))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(gradient)
    painter.drawRoundedRect(QRectF(0, 0, width, height), height / 2, height / 2)
    painter.end()
    return QIcon(pixmap)


class PresetButton(QToolButton):

    ICON = QSize(38, 14)

    def __init__(self, label: str, swatch: tuple[str, str], tooltip: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setText(label)
        self.setIcon(gradient_icon(*swatch, self.ICON.width(), self.ICON.height()))
        self.setIconSize(self.ICON)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.setCheckable(True)
        self.setAutoRaise(False)
        self.setProperty("preset", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)
        self.setAccessibleName(f"{label} preset")
        if tooltip:
            self.setToolTip(tooltip)


class FlowLayout(QLayout):

    def __init__(self, parent: QWidget | None = None, *, spacing: int = 6) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._gap = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _arrange(self, rect: QRect, *, apply: bool) -> int:
        m = self.contentsMargins()
        area = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_height = area.x(), area.y(), 0
        for item in self._items:
            if item.isEmpty():
                continue
            hint = item.sizeHint()
            if x > area.x() and x + hint.width() > area.right() + 1:
                x = area.x()
                y += line_height + self._gap
                line_height = 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._gap
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + m.bottom()


def round_popup(box):
    view = QListView()
    box.setView(view)
    view.viewport().setAutoFillBackground(False)
    popup = view.window()
    popup.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
    popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    popup.installEventFilter(_RoundedPopup(popup))
    popup.layout().setContentsMargins(6, 6, 6, 6)
    return box


class _RoundedPopup(QObject):

    def eventFilter(self, popup, event) -> bool:
        if event.type() != QEvent.Type.Paint:
            return False
        palette = popup.palette()
        fill = palette.color(QPalette.ColorRole.Base)
        fill.setAlphaF(0.9)
        p = QPainter(popup)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(fill)
        edge = palette.color(QPalette.ColorRole.WindowText)
        edge.setAlphaF(0.14)
        p.setPen(QPen(edge, 1))
        radius = getattr(QApplication.instance(), "_radius", 18) * 2 / 3
        p.drawRoundedRect(QRectF(popup.rect()).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        return True


class _WindowGlass(QObject):

    def eventFilter(self, window, event) -> bool:
        if event.type() != QEvent.Type.Paint:
            return False
        owner = window.parentWidget()
        root = owner.window().findChild(BackgroundRoot) if owner is not None else None
        if root is None or root.pixmap is None:
            return False
        picture = root.pixmap
        scale = max(window.width() / picture.width(), window.height() / picture.height())
        target = QRectF(0, 0, picture.width() * scale, picture.height() * scale)
        target.moveCenter(QRectF(window.rect()).center())
        p = QPainter(window)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawPixmap(target, picture, QRectF(picture.rect()))
        return True


def window_glass(window: QWidget) -> None:
    window.installEventFilter(_WindowGlass(window))
