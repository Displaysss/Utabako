from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from app.gui.pages.base import muted, secondary


class MiniPlayer(QWidget):
    restore = Signal()

    def __init__(self, player, parent: QWidget | None = None) -> None:
        flags = Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        super().__init__(parent, flags)
        self.player = player
        self.setWindowTitle("Utabako mini player")
        self.setFixedWidth(340)
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.cover, self.title, self.artist = QLabel(), QLabel("Nothing playing"), muted(QLabel())
        self.cover.setFixedSize(48, 48)
        names = QVBoxLayout()
        for label in (self.title, self.artist):
            label.setTextFormat(Qt.TextFormat.PlainText)
            names.addWidget(label)
        top.addWidget(self.cover)
        top.addLayout(names, 1)
        layout.addLayout(top)
        controls = QHBoxLayout()
        self.play_button = secondary(QPushButton("Play"))
        for button, action in ((secondary(QPushButton("Prev")), player.previous_button.click),
                               (self.play_button, player.play_button.click),
                               (secondary(QPushButton("Next")), player.next_button.click),
                               (secondary(QPushButton("Full window")), self.restore.emit)):
            button.clicked.connect(lambda _checked=False, run=action: run())
            controls.addWidget(button)
        layout.addLayout(controls)
        self.up_next, self.queue = muted(QLabel()), muted(QLabel())
        for label in (self.up_next, self.queue):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            layout.addWidget(label)
        player.changed.connect(self.refresh)

    def refresh(self) -> None:
        source = self.player
        if source.playlist.current:
            self.title.setText(source.title.text())
            self.artist.setText(source.artist.text())
            self.cover.setPixmap(source.cover.pixmap())
        self.play_button.setText(source.play_button.text())
        items, index = source.playlist.paths, source.playlist.index
        coming = [Path(p).stem for p in items[index + 1:index + 4]]
        self.up_next.setText("Up next:\n" + "\n".join(coming) if coming else "")
        self.adjustSize()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.windowHandle() is not None:
            self.windowHandle().startSystemMove()

    def closeEvent(self, event) -> None:
        event.ignore()
        self.restore.emit()
