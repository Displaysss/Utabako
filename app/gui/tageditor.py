from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton

from app.gui.widgets import round_popup
from app.gui import previewlogic
from app.gui.picturedialog import PictureDialog
from app.gui.pages.base import line_input, muted, primary, secondary, surface


class TagEditor(QFrame):
    add_requested = Signal(str, dict)
    closed = Signal()
    albums_requested = Signal(dict, str, str)

    pictures_requested = Signal(str, dict, str, str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        surface(self)
        self._before: dict = {}
        form = QFormLayout(self)
        form.setContentsMargins(16, 16, 16, 16)
        form.setVerticalSpacing(8)
        self.note = muted(QLabel(""))
        self.note.setWordWrap(True)
        form.addRow(self.note)
        self.fields: dict[str, QLineEdit] = {}
        for key, label in previewlogic.FIELDS:
            self.fields[key] = line_input(QLineEdit(), accessible_name=label)
            form.addRow(muted(QLabel(label)), self.fields[key])
        self.find = secondary(QPushButton("Find albums"))
        self.albums = round_popup(QComboBox())
        self.albums.setAccessibleName("Albums found")
        self.albums.hide()
        self._options: list[dict] = []
        row = QHBoxLayout()
        row.addWidget(self.find)
        row.addWidget(self.albums, 1)
        form.addRow(muted(QLabel("Other albums")), row)
        self.find.clicked.connect(self._find)
        self.albums.activated.connect(self._pick)
        self.pictures: dict = {}
        self.picture_buttons: dict[str, QPushButton] = {}
        row = QHBoxLayout()
        for kind, label in (("cover", "Choose cover"), ("artist", "Choose artist picture")):
            b = secondary(QPushButton(label))
            b.clicked.connect(lambda _checked=False, k=kind: self._find_pictures(k))
            self.picture_buttons[kind] = b
            row.addWidget(b)
        row.addStretch(1)
        form.addRow(muted(QLabel("Pictures")), row)
        buttons = QHBoxLayout()
        self.add = primary(QPushButton("Add to queue"))
        cancel = secondary(QPushButton("Cancel"))
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(self.add)
        form.addRow(buttons)
        self.add.clicked.connect(self._add)
        cancel.clicked.connect(self.closed.emit)
        self.hide()

    def show_track(self, info: dict) -> None:
        self._before = info
        self._options = []
        self.pictures = {}
        for kind, label in (("cover", "Choose cover"), ("artist", "Choose artist picture")):
            self.picture_buttons[kind].setText(label)
            self.picture_buttons[kind].setEnabled(True)
        self.albums.hide()
        self.find.setEnabled(True)
        self.find.setText("Find albums")
        for key, field in self.fields.items():
            field.setText(info[key])
        self.note.setText(f"{info['badge']} track. An empty album or year is filled in while downloading.")
        self.show()
        self.fields["title"].setFocus()

    def _find(self) -> None:
        self.find.setEnabled(False)
        self.find.setText("Searching ...")
        self.albums_requested.emit(self._before, self.fields["title"].text(), self.fields["artists"].text())

    def show_albums(self, info: dict, options: list) -> None:
        if info is not self._before:
            return
        self._options = options
        self.find.setEnabled(True)
        self.find.setText("Find albums")
        self.albums.clear()
        self.albums.addItems([" · ".join(p for p in (o["name"], o["year"], o["kind"]) if p) for o in options])
        self.albums.setCurrentIndex(-1)
        self.albums.setPlaceholderText("Choose an album")
        self.albums.setVisible(bool(options))
        if not options:
            self.note.setText("No albums found. You can type one.")

    def _pick(self, index: int) -> None:
        chosen = self._options[index]
        self.fields["album"].setText(chosen["name"])
        self.fields["year"].setText(chosen["year"])

    def _find_pictures(self, kind: str) -> None:
        self.picture_buttons[kind].setEnabled(False)
        self.picture_buttons[kind].setText("Loading ...")
        self.pictures_requested.emit(kind, self._before, self.fields["title"].text(), self.fields["artists"].text())

    def show_pictures(self, kind: str, info: dict, found: list) -> None:
        if info is not self._before or not self.isVisible():
            return
        button = self.picture_buttons[kind]
        button.setEnabled(True)
        dialog = PictureDialog("Cover" if kind == "cover" else "Artist picture", found, self)
        if dialog.exec():
            self.pictures[kind] = dialog.choice()
        dialog.deleteLater()
        name = "cover" if kind == "cover" else "artist picture"
        button.setText(f"{name.capitalize()} chosen" if kind in self.pictures else f"Choose {name}")

    def _add(self) -> None:
        try:
            changed = previewlogic.edits(self._before, {k: f.text() for k, f in self.fields.items()})
        except ValueError as exc:
            self.note.setText(str(exc))
            return
        index = self.albums.currentIndex()
        if index >= 0 and self.fields["album"].text().strip() == self._options[index]["name"]:
            chosen = self._options[index]
            changed.update({k: chosen[k] for k in ("track_no", "track_total") if chosen[k]})
        if self.pictures:
            changed["pictures"] = dict(self.pictures)
        self.add_requested.emit(f"https://music.youtube.com/watch?v={self._before['video_id']}", changed)
