from __future__ import annotations

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QPlainTextEdit, QVBoxLayout

from app.gui.widgets import window_glass
from app.core import bulk
from app.gui.pages.base import line_input, multiline_input, muted

FIELDS = (("album", "Album"), ("album_artist", "Album artist"), ("artist", "Artist"))


class BulkEditDialog(QDialog):
    def __init__(self, items, parent=None) -> None:
        super().__init__(parent)
        window_glass(self)
        self.items = items
        self.setWindowTitle(f"Edit tags of {len(items)} song(s)")
        self.resize(520, 480)
        lay = QVBoxLayout(self)
        note = muted(QLabel("Leave a field empty to keep each song's own value."))
        lay.addWidget(note)
        form = QFormLayout()
        self.fields = {}
        for key, label in FIELDS:
            field = line_input(QLineEdit(), accessible_name=label)
            values = {getattr(t, key) or "" for _p, t in items}
            field.setPlaceholderText(values.pop() if len(values) == 1 else "(different values)")
            field.textChanged.connect(lambda _t: self.update_preview())
            form.addRow(label, field)
            self.fields[key] = field
        lay.addLayout(form)
        lay.addWidget(QLabel("How Tuneo is expected to group them"))
        self.preview = multiline_input(QPlainTextEdit(), accessible_name="Grouping preview")
        self.preview.setReadOnly(True)
        lay.addWidget(self.preview, 1)
        std = QDialogButtonBox.StandardButton
        self.buttons = QDialogButtonBox(std.Apply | std.Cancel)
        self.buttons.button(std.Apply).clicked.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
        self.update_preview()

    def changes(self) -> dict:
        return bulk.clean({key: field.text() for key, field in self.fields.items()})

    def update_preview(self) -> None:
        groups = bulk.preview(self.items, self.changes())
        self.preview.setPlainText("\n\n".join(
            f"{album} - {owner} ({len(titles)})\n" + "\n".join(f"    {t}" for t in titles)
            for album, owner, titles in groups))
        std = QDialogButtonBox.StandardButton
        self.buttons.button(std.Apply).setEnabled(bool(self.changes()))
