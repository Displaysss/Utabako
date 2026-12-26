from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout

from app.core import manualsync, paths, peaks
from app.core.download import tools
from app.core.tagger.files import handler_for
from app.gui.format import format_eta
from app.gui.lyricsview import LyricsWindow
from app.gui.lyricsviewlogic import build
from app.gui.pages.base import muted, secondary, surface
from app.gui.playerlogic import PlayList
from app.gui.syncdialog import SyncDialog
from app.gui.synclogic import TapSync


class PlayerBar(QFrame):
    changed = Signal()
    moved = Signal(int, int)

    def __init__(self, notify, parent=None, settings=None, output_dir=None, tasks=None) -> None:
        super().__init__(parent)
        surface(self)
        self.notify = notify
        self.settings, self.output_dir, self.tasks = settings, output_dir, tasks
        self.reviewed = lambda _path: None
        self.syncing = False
        self.playlist = PlayList()
        self.media = None
        self.song: tuple[str, str] = ("", "")
        self.art, self.art_data = QPixmap(), None
        row = QHBoxLayout(self)
        self.cover = QLabel()
        self.cover.setFixedSize(48, 48)
        row.addWidget(self.cover)
        names = QVBoxLayout()
        self.title, self.artist = QLabel(), muted(QLabel())
        for label in (self.title, self.artist):
            label.setFixedWidth(150)
            label.setTextFormat(Qt.TextFormat.PlainText)
            names.addWidget(label)
        row.addLayout(names)
        self.previous_button, self.play_button, self.next_button = (
            secondary(QPushButton(text)) for text in ("Prev", "Play", "Next"))
        for button in (self.previous_button, self.play_button, self.next_button):
            row.addWidget(button)
        self.seek = QSlider(Qt.Orientation.Horizontal)
        self.seek.setAccessibleName("Position")
        row.addWidget(self.seek, 1)
        self.time = muted(QLabel("0:00"))
        row.addWidget(self.time)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setAccessibleName("Volume")
        self.volume.setRange(0, 100)
        self.volume.setValue(70)
        self.volume.setFixedWidth(80)
        row.addWidget(self.volume)
        self.lyrics_button = secondary(QPushButton("Lyrics"))
        row.addWidget(self.lyrics_button)
        self.sync_button = secondary(QPushButton("Sync"))
        row.addWidget(self.sync_button)
        self.sync_button.clicked.connect(self.sync_lyrics)
        self.lyrics_window = None
        self._lines, self._song = [], ""
        self.lyrics_button.clicked.connect(self.show_lyrics)
        self.previous_button.clicked.connect(self.previous)
        self.play_button.clicked.connect(self.toggle)
        self.next_button.clicked.connect(lambda: self.playlist.step(1) and self._start())
        self.hide()

    def _ensure(self) -> bool:
        if self.media is not None:
            return True
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
        except ImportError:
            self.notify("Playing needs one more package: python -m pip install -r requirements.txt")
            return False

        self.media, self.output = QMediaPlayer(self), QAudioOutput(self)
        self.media.setAudioOutput(self.output)
        self.output.setVolume(self.volume.value() / 100)
        self.volume.valueChanged.connect(lambda v: self.output.setVolume(v / 100))
        self.media.durationChanged.connect(lambda d: self.seek.setRange(0, d))
        self.media.positionChanged.connect(self._position)
        self.seek.sliderMoved.connect(self.media.setPosition)
        self.seek.actionTriggered.connect(lambda _a: self.media.setPosition(self.seek.sliderPosition()))
        self.media.playbackStateChanged.connect(
            lambda s: self.play_button.setText("Pause" if s == QMediaPlayer.PlaybackState.PlayingState else "Play"))
        self.media.mediaStatusChanged.connect(
            lambda s: s == QMediaPlayer.MediaStatus.EndOfMedia and not self.syncing and self.playlist.step(1) and self._start())
        self.media.playbackStateChanged.connect(lambda _s: self.changed.emit())
        self.media.errorOccurred.connect(lambda _e, text: self.notify(f"Cannot play: {text}"))
        return True

    def play(self, paths: list[str], index: int = 0) -> None:
        self.playlist = PlayList(paths, index)
        if self.playlist.current:
            self._start()

    def _start(self) -> None:
        path = self.playlist.current
        if not Path(path).is_file():
            self.notify(f"File not found: {path}")
            return
        if not self._ensure():
            return
        self._show(path)
        self.media.setSource(QUrl.fromLocalFile(path))
        self.media.play()

    def _show(self, path: str) -> None:
        title, artist, pixmap = Path(path).stem, "", QPixmap()
        self._lines = []
        self.art_data = None
        try:
            tags = handler_for(path).read(path)
            title, artist = tags.title or title, tags.artist or ""
            self._lines = build(tags.lyrics, tags.synced)
            if tags.cover:
                pixmap.loadFromData(tags.cover.data)
                self.art_data = tags.cover.data
        except Exception:
            pass
        for label, text in ((self.title, title), (self.artist, artist)):
            label.setText(label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, 150))
            label.setToolTip(text)
        self.song, self.art = (title, artist), pixmap
        if not pixmap.isNull():
            pixmap = pixmap.scaled(48, 48, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self.cover.setPixmap(pixmap)
        self._song = title
        self.changed.emit()
        if self.lyrics_window is not None:
            self.lyrics_window.set_lines(title, self._lines)
        self.show()

    @property
    def lines(self) -> list:
        return self._lines

    def _position(self, ms: int) -> None:
        self.moved.emit(ms, self.media.duration())
        if self.lyrics_window is not None and self.lyrics_window.isVisible():
            self.lyrics_window.set_position(ms)
        if not self.seek.isSliderDown():
            self.seek.setValue(ms)
        self.time.setText(f"{format_eta(ms / 1000)} / {format_eta(self.media.duration() / 1000)}")

    def show_lyrics(self) -> None:
        if self.lyrics_window is None:
            self.lyrics_window = LyricsWindow(self)
            self.lyrics_window.seek_requested.connect(lambda ms: self.media and self.media.setPosition(ms))
            self.lyrics_window.set_lines(self._song, self._lines)
        self.lyrics_window.show()
        self.lyrics_window.raise_()
        if self.media is not None:
            self.lyrics_window.set_position(self.media.position())

    def sync_lyrics(self) -> None:
        path = self.playlist.current
        sync = TapSync(self._lines)
        if not path:
            self.notify("Play a song first.")
            return
        if not self._ensure():
            return
        if self.media.source().isEmpty():
            self.media.setSource(QUrl.fromLocalFile(path))
        dialog = SyncDialog(sync, self.media, self)
        dialog.suggested_name = str(Path(path).with_suffix(".lrc"))

        def show_peaks(data: bytes) -> None:
            try:
                dialog.wave.peaks = data
                dialog.wave.update()
            except RuntimeError:
                pass

        if self.tasks is not None:
            ffmpeg = tools.download_tools(self.settings())[0]
            self.tasks.submit(lambda: peaks.load(path, paths.data_dir() / "peaks", ffmpeg), show_peaks)
        self.syncing = True
        try:
            accepted = dialog.exec()
        finally:
            self.syncing = False
        if not accepted:
            return
        self.release()
        try:
            message = manualsync.save(self.settings(), path, sync.document(), sync.mode(), self.output_dir())
            if not message.endswith("Nothing was changed."):
                self.reviewed(path)
            self.notify(message)
        except Exception as exc:
            self.notify(f"Could not save the timing: {exc}")
        self._start()

    def toggle(self) -> None:
        if self.media is None or not self.playlist.current:
            return
        if self.play_button.text() == "Pause":
            self.media.pause()
        elif self.media.source().isEmpty():
            self._start()
        else:
            self.media.play()

    def previous(self) -> None:
        if self.media is None:
            return
        self.playlist.back(self.media.position())
        self._start()

    def release(self) -> None:
        if self.media is not None:
            self.media.stop()
            self.media.setSource(QUrl())
