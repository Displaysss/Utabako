from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QButtonGroup, QFormLayout, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget

from app import __version__
from app.core import app_update
from app.gui import hover
from app.gui.context import AppContext
from app.gui.generalsettings import GeneralSettings
from app.gui.pages.base import Page, muted, page_header, secondary, surface
from app.gui.phonecard import PhoneCard

TABS = (("general", "General"), ("appearance", "Appearance"))


class SettingsPage(Page):
    page_id = "settings"

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(ctx, parent)
        self.setObjectName("page_settings")
        svc = ctx.service
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(page_header("Settings"))
        head.addStretch(1)
        self.live_note = muted(QLabel("Changes apply live"))
        self.live_note.hide()
        head.addWidget(self.live_note)
        self.tab_group = QButtonGroup(self)
        self.tab_group.setExclusive(True)
        self.tab_buttons: dict[str, QPushButton] = {}
        for key, label in TABS:
            b = QPushButton(label)
            b.setProperty("chip", True)
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            b.setAccessibleName(f"{label} settings")
            b.clicked.connect(lambda _checked=False, k=key: self.show_tab(k))
            self.tab_group.addButton(b)
            head.addWidget(b)
            self.tab_buttons[key] = b
        lay.addLayout(head)
        self.tab_stack = QStackedWidget()
        lay.addWidget(self.tab_stack, 1)

        general = QWidget()
        glay = QVBoxLayout(general)
        glay.setContentsMargins(0, 0, 0, 0)
        glay.setSpacing(12)
        card = surface(QFrame())
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(20, 20, 20, 20)
        card_layout.setSpacing(14)
        note = muted(QLabel("Changes below are saved at once and used for songs added from now on. "
                            "How the app looks is on the Appearance tab."))
        note.setWordWrap(True)
        card_layout.addWidget(note)
        form = QFormLayout()
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(8)
        self.data_label = QLabel(str(svc.data_dir()))
        self.out_label = QLabel(str(svc.output_dir()))
        self.tools_label = QLabel("checking ...")
        self.tools_label.setWordWrap(True)
        for label in (self.data_label, self.out_label, self.tools_label):
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            label.setWordWrap(True)
        self.tools_label.setAccessibleName("Installed tools")
        self.data_label.setAccessibleName("Data folder path")
        self.out_label.setAccessibleName("Music folder path")
        for caption, value in (("Version", QLabel(__version__)), ("Data folder", self.data_label), ("Music folder", self.out_label),
                               ("Tools", self.tools_label), ("Updates", self._update_row())):
            name = muted(QLabel(caption))
            name.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            form.addRow(name, value)
        card_layout.addLayout(form)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.open_data = secondary(QPushButton("Open data folder"))
        self.open_music = secondary(QPushButton("Open music folder"))
        buttons.addWidget(self.open_data)
        buttons.addWidget(self.open_music)
        buttons.addStretch(1)
        card_layout.addLayout(buttons)
        glay.addWidget(card)
        self.everyday = GeneralSettings(self.ctx, lambda: self.out_label.setText(str(svc.output_dir())))
        glay.addWidget(self.everyday)
        glay.addWidget(PhoneCard(self.ctx))
        glay.addStretch(1)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(general)
        general.setAutoFillBackground(False)
        scroll.viewport().setAutoFillBackground(False)
        self.general = scroll
        self.tab_stack.addWidget(scroll)
        self.appearance = None

        self.open_data.clicked.connect(lambda: self._open(svc.data_dir()))
        self.open_music.clicked.connect(lambda: self._open(svc.output_dir()))
        self._checked = False
        self._tab = "general"
        self.tab_buttons["general"].setChecked(True)
        ctx.bridge.settings_changed.connect(self._settings_changed)

    @property
    def tab(self) -> str:
        return self._tab

    def _update_row(self) -> QWidget:
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        self.update_button = secondary(QPushButton("Update yt-dlp"))
        self.update_note = muted(QLabel(""))
        self.update_note.setWordWrap(True)
        self.update_button.clicked.connect(self._update_ytdlp)
        self.check_button = secondary(QPushButton("Check for updates"))
        self.check_button.clicked.connect(self._check_app)
        lay.addWidget(self.check_button)
        lay.addWidget(self.update_button)
        lay.addWidget(self.update_note, 1)
        return row

    def _check_app(self) -> None:
        def done(result) -> None:
            message, page = result
            self.check_button.setEnabled(True)
            self.update_note.setText(message)
            if page:
                QDesktopServices.openUrl(QUrl(page))

        self.check_button.setEnabled(False)
        self.update_note.setText("Checking ...")
        self.ctx.tasks.submit(app_update.check, done, lambda exc: done((f"Could not check: {exc}", None)))

    def _update_ytdlp(self) -> None:
        def done(message: str) -> None:
            self.update_button.setEnabled(True)
            self.update_note.setText(message)

        self.update_button.setEnabled(False)
        self.update_note.setText("Updating ...")
        self.ctx.tasks.submit(self.ctx.service.update_ytdlp, done, lambda exc: done(f"Update failed: {exc}"))

    def show_tab(self, key: str) -> None:
        if key not in self.tab_buttons:
            key = "general"
        if key == "appearance" and self.appearance is None:
            from app.gui.pages.appearance import AppearancePanel

            self.appearance = AppearancePanel(self.ctx)
            hover.install_tree(self.appearance, self.ctx.motion_enabled)
            self.tab_stack.addWidget(self.appearance)
        self._tab = key
        self.live_note.setVisible(key == "appearance")
        self.tab_buttons[key].setChecked(True)
        self.tab_stack.setCurrentWidget(self.appearance if key == "appearance" else self.general)
        if key == "appearance":
            self.appearance.sync()

    @staticmethod
    def _open(path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def on_show(self) -> None:
        self.everyday.sync()
        if self._tab == "appearance" and self.appearance is not None:
            self.appearance.sync()
        if not self._checked:
            self._checked = True
            self.ctx.tasks.submit(self.ctx.service.tool_report, self._show_tools, lambda exc: self.tools_label.setText(f"could not check: {exc}"))

    def _show_tools(self, report: dict) -> None:
        def line(name, info):
            return f"{name}: " + (f"{info.version or 'found'} ({info.path})" if info.found else "not found")

        yt = report.get("yt_dlp")
        self.tools_label.setText("\n".join([line("ffmpeg", report["ffmpeg"]), line("JavaScript runtime", report["js_runtime"]),
                                            f"yt-dlp: {yt or 'not installed'}"]))

    def _settings_changed(self, _event) -> None:
        self.out_label.setText(str(self.ctx.service.output_dir()))
