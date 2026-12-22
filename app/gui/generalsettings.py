from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QPushButton

from app.core import paths
from app.core.sync import models
from app.core.sync.client import SyncWorker
from app.gui.widgets import round_popup
from app.gui.pages.base import muted, secondary, surface

CHOICES = (
    ("lyrics_mode", "Lyrics", (("jp", "Japanese"), ("romaji", "Romaji"), ("jp_romaji", "Japanese and romaji"),
                               ("en", "English"), ("both", "Both"))),
    ("embed_format", "Embed format", (("compatible", "Compatible (timed text)"), ("standard", "Standard"), ("plain", "Plain"))),
    ("audio_format", "Audio format", (("mp3", "MP3"), ("m4a", "M4A"))),
    ("max_concurrent_downloads", "Downloads at once", tuple((n, str(n)) for n in (1, 2, 3, 4))),
    ("whisper_model", "Sync model", tuple((m, m.capitalize()) for m in ("auto", "tiny", "base", "small", "medium", "large"))),
)
TOGGLES = (("prefer_topic", "Use the Topic track when a video has one"), ("auto_sync", "Time lyrics that have no timestamps"))


def download_model(setting: str, cancel) -> str:
    worker = SyncWorker()
    try:
        name = models.resolve_model(setting, models.total_ram_gb())
        info = worker.download_model(name, str(paths.models_dir()), cancel=cancel)
        return f"The {name} model {'was already there' if info.get('already') else 'was downloaded'}."
    finally:
        worker.close()


class GeneralSettings(QFrame):
    def __init__(self, ctx, on_folder_changed, parent=None) -> None:
        super().__init__(parent)
        surface(self)
        self.ctx = ctx
        self._folder_changed = on_folder_changed
        self._task = None
        form = QFormLayout(self)
        form.setContentsMargins(20, 20, 20, 20)
        form.setVerticalSpacing(10)
        self.combos: dict[str, QComboBox] = {}
        for key, label, choices in CHOICES:
            box = round_popup(QComboBox())
            box.setAccessibleName(label)
            for value, text in choices:
                box.addItem(text, value)
            box.activated.connect(lambda _i, k=key, b=box: self.save(k, b.currentData()))
            self.combos[key] = box
            form.addRow(muted(QLabel(label)), box)
        self.toggles: dict[str, QCheckBox] = {}
        for key, label in TOGGLES:
            check = QCheckBox(label)
            check.clicked.connect(lambda on, k=key: self.save(k, on))
            self.toggles[key] = check
            form.addRow(check)
        row = QHBoxLayout()
        folder = secondary(QPushButton("Change music folder ..."))
        self.model_button = secondary(QPushButton("Download sync model"))
        row.addWidget(folder)
        row.addWidget(self.model_button)
        row.addStretch(1)
        form.addRow(row)
        self.status = muted(QLabel(""))
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow(self.status)
        folder.clicked.connect(self._choose_folder)
        self.model_button.clicked.connect(self._model)
        self.sync()

    def sync(self) -> None:
        settings = self.ctx.service.settings
        for key, box in self.combos.items():
            box.setCurrentIndex(box.findData(getattr(settings, key)))
        for key, check in self.toggles.items():
            check.setChecked(bool(getattr(settings, key)))

    def save(self, key: str, value) -> None:
        try:
            self.ctx.service.update_settings(**{key: value})
        except Exception as exc:
            self.status.setText(f"Not saved: {exc}")
            self.sync()

    def _choose_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Music folder", str(self.ctx.service.output_dir()))
        if path:
            self.save("output_dir", path)
            self._folder_changed()

    def _model(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._finished("Download cancelled.")
            return
        self.model_button.setText("Cancel download")
        self.status.setText("Downloading the model. This can take several minutes.")
        setting = self.ctx.service.settings.whisper_model
        self._task = self.ctx.tasks.submit(lambda cancel: download_model(setting, cancel), self._finished,
                                           lambda exc: self._finished(f"The model was not downloaded: {exc}"), wants_cancel=True)

    def _finished(self, text: str) -> None:
        self._task = None
        self.model_button.setText("Download sync model")
        self.status.setText(text)
