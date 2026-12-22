from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QLabel, QListView, QListWidget,
                               QListWidgetItem, QPushButton, QSlider, QVBoxLayout)

from app.gui.widgets import window_glass
from app.core.picture_edits import crop_box


class PictureDialog(QDialog):
    def __init__(self, title: str, found: list, parent=None) -> None:
        super().__init__(parent)
        window_glass(self)
        self.setWindowTitle(title)
        self._items: list[tuple[str, QPixmap]] = []
        lay = QVBoxLayout(self)
        self.list = QListWidget()
        self.list.setViewMode(QListView.ViewMode.IconMode)
        self.list.setIconSize(QSize(96, 96))
        self.list.setMovement(QListView.Movement.Static)
        self.list.setAccessibleName("Pictures found")
        lay.addWidget(self.list)
        browse = QPushButton("From a file ...")
        browse.clicked.connect(self._browse)
        lay.addWidget(browse)
        self.preview = QLabel("Choose a picture")
        self.preview.setFixedSize(260, 260)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.preview, 0, Qt.AlignmentFlag.AlignHCenter)
        form = QFormLayout()
        self.sliders: list[QSlider] = []
        for name, low, high, start in (("Zoom", 100, 400, 100), ("Left / right", 0, 100, 50), ("Up / down", 0, 100, 50)):
            s = QSlider(Qt.Orientation.Horizontal)
            s.setRange(low, high)
            s.setValue(start)
            s.setAccessibleName(name)
            s.valueChanged.connect(self._render)
            form.addRow(name, s)
            self.sliders.append(s)
        lay.addLayout(form)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        lay.addWidget(self.buttons)
        self.list.currentRowChanged.connect(self._render)
        for source, url, data in found:
            pix = QPixmap()
            if pix.loadFromData(data):
                self._add(source, url, pix)
        self.resize(420, 640)

    def _add(self, name: str, src: str, pix: QPixmap) -> None:
        self._items.append((src, pix))
        self.list.addItem(QListWidgetItem(QIcon(pix), f"{name}\n{pix.width()}×{pix.height()}"))

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose a picture", "", "Pictures (*.png *.jpg *.jpeg *.webp *.bmp)")
        pix = QPixmap(path) if path else QPixmap()
        if not pix.isNull():
            self._add(Path(path).name, path, pix)
            self.list.setCurrentRow(len(self._items) - 1)

    def _crop(self) -> list[float]:
        zoom, x, y = (s.value() / 100 for s in self.sliders)
        return [zoom, x, y]

    def _render(self, *_args) -> None:
        row = self.list.currentRow()
        if row < 0:
            return
        pix = self._items[row][1]
        left, top, right, bottom = crop_box(pix.width(), pix.height(), *self._crop())
        self.preview.setPixmap(pix.copy(left, top, right - left, bottom - top).scaled(
            self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)

    def choice(self) -> dict:
        return {"src": self._items[self.list.currentRow()][0], "crop": self._crop()}
