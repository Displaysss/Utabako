from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget, QMessageBox, QPushButton,
                               QVBoxLayout)

from app.gui.widgets import window_glass
from app.gui.format import format_eta
from app.gui.pages.base import primary, secondary
from app.gui.synclogic import TapSync
from app.gui.waveform import Waveform


class SyncDialog(QDialog):
    def __init__(self, sync: TapSync, media, parent=None, peaks: bytes = b"") -> None:
        super().__init__(parent)
        window_glass(self)
        self.sync, self.media = sync, media
        self.setWindowTitle("Tap to sync")
        self.resize(720, 620)
        self.selected = -1
        self.suggested_name = "lyrics.lrc"
        lay = QVBoxLayout(self)
        hint = QLabel("Space: tap a line. Backspace: undo. P: pause. Click a line or marker to select it; Left / Right nudge it 0.1 s; Enter previews it. Drag markers to move them.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.wave = Waveform(sync.times)
        self.wave.peaks = peaks
        self.wave.picked.connect(self.select)
        self.wave.moved.connect(self.move_line)
        self.wave.seek.connect(media.setPosition)
        lay.addWidget(self.wave)
        self.list = QListWidget()
        self.list.itemClicked.connect(lambda item: self.select(self.list.row(item)))
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        lay.addWidget(self.list, 1)
        self.time = QLabel("0:00")
        lay.addWidget(self.time)
        row = QHBoxLayout()
        buttons = [secondary(QPushButton(t)) for t in ("Tap", "Undo", "Play / Pause", "Cancel")]
        self.save_button = primary(QPushButton("Save"))
        for button, action in zip(buttons + [self.save_button], (self.tap, self.undo, self.pause, self.reject, self.accept)):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setAutoDefault(False)
            button.clicked.connect(action)
            row.addWidget(button)
        lay.addLayout(row)
        tools = QHBoxLayout()
        for text, action in (("Line -0.1 s", lambda: self.nudge(-100)), ("Line +0.1 s", lambda: self.nudge(100)),
                             ("All -0.1 s", lambda: self.shift(-100)), ("All +0.1 s", lambda: self.shift(100)),
                             ("Preview line", self.preview), ("Start over", self.start_over),
                             ("Import .lrc", self.import_lrc), ("Export .lrc", self.export_lrc)):
            button = secondary(QPushButton(text))
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setAutoDefault(False)
            button.clicked.connect(action)
            tools.addWidget(button)
            if text == "Export .lrc":
                self.export_button = button
        lay.addLayout(tools)
        for key, action in (("Space", self.tap), ("Backspace", self.undo), ("P", self.pause), ("Left", lambda: self.nudge(-100)),
                            ("Right", lambda: self.nudge(100)), ("Return", self.preview)):
            QShortcut(QKeySequence(key), self, activated=action)
        media.positionChanged.connect(self._position)
        self.finished.connect(lambda _r: media.positionChanged.disconnect(self._position))
        self.refresh()
        media.setPosition(0)
        media.play()

    def _position(self, ms: int) -> None:
        self.time.setText(format_eta(ms / 1000))
        self.wave.set_position(ms)

    def tap(self) -> None:
        if self.sync.stamp(self.media.position()):
            self.selected = -1
            self.refresh()

    def undo(self) -> None:
        back = self.sync.undo()
        if back is not None:
            self.selected = -1
            self.media.setPosition(back)
            self.media.play()
            self.refresh()

    def pause(self) -> None:
        playing = self.media.playbackState() == self.media.PlaybackState.PlayingState
        self.media.pause() if playing else self.media.play()

    def select(self, i: int) -> None:
        if i < len(self.sync.times):
            self.selected = i
            self.refresh()

    def move_line(self, i: int, ms: int) -> None:
        self.sync.move(i, ms)
        self.refresh()

    def nudge(self, delta: int) -> None:
        if 0 <= self.selected < len(self.sync.times):
            self.move_line(self.selected, self.sync.times[self.selected] + delta)

    def shift(self, delta: int) -> None:
        self.sync.shift(delta)
        self.refresh()

    def preview(self) -> None:
        if 0 <= self.selected < len(self.sync.times):
            self.media.setPosition(max(0, self.sync.times[self.selected] - 1000))
            self.media.play()

    def start_over(self) -> None:
        self.sync.times.clear()
        self.selected = -1
        self.refresh()
        self.media.setPosition(0)
        self.media.play()

    def import_lrc(self) -> None:
        self.media.pause()
        name, _ = QFileDialog.getOpenFileName(self, "Import lyrics", "", "Lyrics (*.lrc *.txt)")
        if name:
            self.load_file(name)

    def load_file(self, name: str) -> None:
        try:
            data = Path(name).read_bytes()
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("cp932")
        except (OSError, UnicodeDecodeError) as exc:
            QMessageBox.warning(self, "Import lyrics", f"Could not read the file: {exc}")
            return
        if self.sync.load(text):
            self.selected = -1
            self.refresh()
        else:
            QMessageBox.warning(self, "Import lyrics", "The file has no lyric lines.")

    def export_lrc(self) -> None:
        name, _ = QFileDialog.getSaveFileName(self, "Export lyrics", self.suggested_name, "LRC (*.lrc)")
        if name:
            try:
                Path(name).write_text(self.sync.lrc(), encoding="utf-8")
            except OSError as exc:
                QMessageBox.warning(self, "Export lyrics", f"Could not write the file: {exc}")

    def refresh(self) -> None:
        times = self.sync.times
        self.list.clear()
        for i, line in enumerate(self.sync.lines):
            stamp = f"{format_eta(times[i] // 1000)}.{times[i] % 1000 // 100}" if i < len(times) else "-:--"
            self.list.addItem(f"{stamp}   {line.original}")
        if self.sync.lines:
            row = self.selected if self.selected >= 0 else min(len(times), len(self.sync.lines) - 1)
            self.list.setCurrentRow(row)
            self.list.scrollToItem(self.list.item(row), QListWidget.ScrollHint.PositionAtCenter)
        self.save_button.setEnabled(self.sync.complete)
        self.export_button.setEnabled(self.sync.complete)
        self.wave.selected = self.selected
        self.wave.update()
