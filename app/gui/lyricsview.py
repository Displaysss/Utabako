from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QSpinBox, QTextBrowser, QVBoxLayout, QWidget

from app.gui.widgets import window_glass
from app.gui.lyricsviewlogic import current_index


class LyricsWindow(QWidget):
    seek_requested = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        window_glass(self)
        self.setWindowTitle("Lyrics")
        self.resize(560, 640)
        self.lines, self.current = [], -1
        lay = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.romaji, self.translation, self.karaoke = QCheckBox("Romaji"), QCheckBox("Translation"), QCheckBox("Karaoke")
        for box in (self.romaji, self.translation, self.karaoke):
            box.setChecked(box is not self.karaoke)
            box.toggled.connect(lambda _on: self.render())
            bar.addWidget(box)
        bar.addStretch(1)
        self.sizes = []
        for name, size in (("Original", 18), ("Romaji", 14), ("Translation", 13)):
            spin = QSpinBox()
            spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            spin.setRange(9, 48)
            spin.setValue(size)
            spin.setAccessibleName(f"{name} font size")
            spin.setToolTip(f"{name} font size")
            spin.valueChanged.connect(lambda _v: self.render())
            bar.addWidget(spin)
            self.sizes.append(spin)
        lay.addLayout(bar)
        self.view = QTextBrowser()
        self.view.setOpenLinks(False)
        self.view.anchorClicked.connect(self._clicked)
        lay.addWidget(self.view, 1)
        self.note = QLabel()
        self.note.setWordWrap(True)
        lay.addWidget(self.note)

    def set_lines(self, title: str, lines: list) -> None:
        self.setWindowTitle(f"Lyrics - {title}")
        self.lines, self.current = lines, -1
        for box, attr in ((self.romaji, "romaji"), (self.translation, "translation")):
            box.setEnabled(any(getattr(x, attr) for x in lines))
        if not lines:
            self.note.setText("This song has no lyrics in its tags.")
        elif any(x.ms is None for x in lines):
            self.note.setText("These lyrics have no timestamps, so they do not follow the song.")
        else:
            self.note.setText("Click a line to jump to it.")
        self.render()

    def set_position(self, ms: int) -> None:
        index = current_index(self.lines, ms)
        if index != self.current:
            self.current = index
            self.render()

    def render(self) -> None:
        original, romaji, translation = (s.value() for s in self.sizes)
        karaoke = self.karaoke.isChecked() and self.current >= 0
        first, last = (max(0, self.current - 1), self.current + 2) if karaoke else (0, len(self.lines))
        base = self.view.palette().text().color().name()
        accent = self.view.palette().highlight().color().name()
        html = []
        for i, line in enumerate(self.lines[first:last], first):
            now = i == self.current
            color = accent if now else base
            zoom = 1.5 if karaoke and now else 1.0
            parts = [(line.original or " ", original)]
            if self.romaji.isChecked() and line.romaji:
                parts.append((line.romaji, romaji))
            if self.translation.isChecked() and line.translation:
                parts.append((line.translation, translation))
            body = "<br>".join(
                f'<span style="font-size:{round(size * zoom)}pt; color:{color}">{escape(text)}</span>' for text, size in parts)
            if line.ms is not None:
                body = f'<a href="seek:{line.ms}" style="text-decoration:none">{body}</a>'
            html.append(f'<p align="center"><a name="l{i}"></a>{body}</p>')
        scroll = self.view.verticalScrollBar().value()
        self.view.setHtml("".join(html))
        if self.current >= 0 and not karaoke:
            self.view.scrollToAnchor(f"l{max(0, self.current - 3)}")
        elif self.current < 0:
            self.view.verticalScrollBar().setValue(scroll)

    def _clicked(self, url: QUrl) -> None:
        if url.scheme() == "seek":
            self.seek_requested.emit(int(url.path()))
