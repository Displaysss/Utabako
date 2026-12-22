from __future__ import annotations

import logging
from typing import Callable

from PySide6.QtCore import QTimer, QByteArray, QEvent, QSize, Qt, Signal
from PySide6.QtGui import QCloseEvent, QKeySequence, QResizeEvent, QShortcut, QPalette, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from app import APP_NAME
from app.core.meta import links
from app.core.service import CoreService
from app.core import library
from app.gui.player import PlayerBar
from app.gui import format as fmt
from app.gui import animate, hover, motion, nav, navicons, uistate
from app.gui.bridge import EventBridge
from app.gui.context import AppContext
from app.gui.pages import build_page
from app.gui.pages.base import Page
from app.gui.tasks import TaskRunner
from app.gui.theme import appearance
from app.gui.theme.backdrop import Backdrop
from app.gui.theme.manager import ThemeManager
from app.gui.mini import MiniPlayer
from app.gui.pages.base import secondary
from app.gui.traylogic import tray_message
from app.gui.widgets import ASSETS, BackgroundRoot, SidebarFrame, ThemeSwitch

log = logging.getLogger(__name__)

DEFAULT_SIZE = (1200, 760)
MIN_SIZE = (900, 600)
SIDEBAR_WIDTH = 196
COMPACT_SIDEBAR_WIDTH = 180
COMPACT_BREAKPOINT = 1024


class MainWindow(QMainWindow):
    page_changed = Signal(str)

    def __init__(self, service: CoreService, *, start_page: str | None = None, state_path=None,
                 confirm_quit: Callable[[], bool] | None = None, restore_geometry: bool = True,
                 theme: ThemeManager | None = None) -> None:
        super().__init__()
        self.service = service
        self._state_path = state_path
        self._confirm_quit = confirm_quit or self._ask_quit
        self._pages: dict[str, Page] = {}
        self._current = ""
        self.setObjectName("mainWindow")
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(*MIN_SIZE)
        self.resize(*DEFAULT_SIZE)

        self.theme = theme or ThemeManager(QApplication.instance(), service, self)
        self.bridge = EventBridge(service.bus, self)
        self.tasks = TaskRunner(self)
        self.ctx = AppContext(service, self.bridge, self.tasks, self.go, self.notify, theme=self.theme, motion_enabled=self.motion_enabled)

        self.setAcceptDrops(True)
        root = BackgroundRoot()
        row = QHBoxLayout(root)
        self._root_layout = row
        row.setContentsMargins(16, 16, 16, 16)
        row.setSpacing(16)
        self._sidebar = self._build_sidebar()
        hover.install_tree(self._sidebar, self.motion_enabled)
        row.addWidget(self._sidebar)
        self._place_sidebar()
        self.stack = QStackedWidget()
        self.stack.setObjectName("pageStack")
        column = QVBoxLayout()
        column.setSpacing(12)
        column.addWidget(self.stack, 1)
        self.player = PlayerBar(self.notify, settings=lambda: service.settings, output_dir=service.output_dir, tasks=self.tasks)
        self.player.reviewed = lambda path: library.mark_reviewed(service.cache, path)
        column.addWidget(self.player)
        row.addLayout(column, 1)
        self.ctx.play, self.ctx.release_player = self.player.play, self.player.release
        self.setCentralWidget(root)
        self._apply_responsive_layout()
        self.backdrop = Backdrop(root, service, self.tasks, self.theme.current_mode, parent=self)
        self.theme.theme_changed.connect(self.backdrop.set_mode)
        self.backdrop.page = self._current or ""

        self.statusBar().setObjectName("appStatusBar")
        self.status_label = QLabel()
        self.status_label.setObjectName("statusLabel")
        self.status_label.setAccessibleName("Queue status")
        self.statusBar().addPermanentWidget(self.status_label)

        for page in nav.PAGES:
            QShortcut(QKeySequence(page.shortcut), self, activated=lambda pid=page.id: self.go(pid))
        QShortcut(QKeySequence("Ctrl+Tab"), self, activated=lambda: self.go(nav.neighbour(self._current, 1)))
        QShortcut(QKeySequence("Ctrl+Shift+Tab"), self, activated=lambda: self.go(nav.neighbour(self._current, -1)))

        self._mini = None
        self._last_status = None
        self.tray = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(QApplication.windowIcon(), self)
            self.tray.setToolTip(APP_NAME)
            self.tray.activated.connect(self._tray_clicked)
            self.tray.messageClicked.connect(self.show_full)
            self.tray.show()
        QShortcut(QKeySequence("Ctrl+M"), self, activated=self.show_mini)
        self.bridge.queue_changed.connect(self.refresh_status)
        self.bridge.settings_changed.connect(self.refresh_status)
        self.bridge.settings_changed.connect(self._on_settings_changed)
        self.bridge.error.connect(self._on_error)

        self._ui = uistate.load(state_path)
        if restore_geometry and self._ui.geometry:
            self.restoreGeometry(QByteArray.fromBase64(self._ui.geometry.encode("ascii")))
        self.go(nav.valid_page(start_page or self._ui.page))
        self.refresh_status()
        self.backdrop.set_mode(self.theme.current_mode)

    def _build_sidebar(self) -> QFrame:
        bar = SidebarFrame()
        bar.setObjectName("sidebar")
        bar.setFixedWidth(SIDEBAR_WIDTH)
        lay = QVBoxLayout(bar)
        self._sidebar_layout = lay
        lay.setContentsMargins(14, 18, 14, 14)
        lay.setSpacing(4)
        title = QLabel(APP_NAME)
        title.setObjectName("appTitle")
        logo = QLabel()
        ratio = self.devicePixelRatioF()
        mark = QPixmap(str(ASSETS / "utabako-icon-256.png"))
        if not mark.isNull():
            mark = mark.scaled(round(28 * ratio), round(28 * ratio), Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
            mark.setDevicePixelRatio(ratio)
            logo.setPixmap(mark)
        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(logo)
        header.addWidget(title, 1)
        lay.addLayout(header)
        lay.addSpacing(14)
        self.nav_pill = QFrame(bar)
        self.nav_pill.setObjectName("navPill")
        self.nav_pill.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.nav_pill.hide()
        self.nav_rows: dict[str, QWidget] = {}
        bar.resized.connect(lambda: self._place_pill(animated=False))
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: dict[str, QPushButton] = {}
        self.nav_badges: dict[str, QLabel] = {}
        for page in nav.PAGES:
            row = QWidget(bar)
            self.nav_rows[page.id] = row
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(0)
            b = QPushButton(page.label)
            b.setObjectName("navButton")
            b.setIconSize(QSize(18, 18))
            b.setFixedHeight(44)
            b.setCheckable(True)
            b.setFlat(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(f"{page.label}  ({page.shortcut})")
            b.clicked.connect(lambda _checked=False, pid=page.id: self.go(pid))
            self.nav_group.addButton(b)
            self.nav_buttons[page.id] = b
            row_layout.addWidget(b, 1)
            if page.id == "queue":
                badge = QLabel("0")
                badge.setObjectName("queueBadge")
                badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
                badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                badge.hide()
                self.nav_badges[page.id] = badge
                row_layout.addWidget(badge)
            lay.addWidget(row)
        QTimer.singleShot(0, self._tint_nav)
        mini_button = secondary(QPushButton("Mini mode"))
        mini_button.setToolTip("Ctrl+M")
        mini_button.clicked.connect(self.show_mini)
        lay.addWidget(mini_button)
        lay.addStretch(1)
        self.queue_summary = QPushButton("QUEUE\nQueue idle")
        self.queue_summary.setObjectName("queueSummary")
        self.queue_summary.setFlat(True)
        self.queue_summary.setFixedHeight(58)
        self.queue_summary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.queue_summary.setToolTip("Open the download queue")
        self.queue_summary.setAccessibleName("Queue summary. Queue idle")
        self.queue_summary.clicked.connect(lambda: self.go("queue"))
        lay.addWidget(self.queue_summary)
        lay.addSpacing(8)
        self.theme_switch = ThemeSwitch()
        self.theme_switch.set_mode(self.theme.current_mode)
        self.theme_switch.mode_chosen.connect(self.theme.set_mode)
        self.theme.theme_changed.connect(self.theme_switch.set_mode)
        lay.addWidget(self.theme_switch)
        return bar

    def _apply_responsive_layout(self) -> None:
        if not hasattr(self, "_root_layout") or not hasattr(self, "_sidebar_layout"):
            return
        compact = self.width() <= COMPACT_BREAKPOINT
        inset = 12 if compact else 16
        gap = 12 if compact else 16
        self._root_layout.setContentsMargins(inset, inset, inset, inset)
        self._root_layout.setSpacing(gap)
        self._sidebar.setFixedWidth(COMPACT_SIDEBAR_WIDTH if compact else SIDEBAR_WIDTH)
        self._sidebar_layout.setContentsMargins(12 if compact else 14, 14 if compact else 18,
                                                12 if compact else 14, 12 if compact else 14)
        self._place_pill(animated=False)
        for page in self._pages.values():
            page_layout = page.layout()
            if page_layout is not None:
                horizontal = 20 if compact else 28
                vertical = 18 if compact else 24
                page_layout.setContentsMargins(horizontal, vertical, horizontal, vertical)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._apply_responsive_layout()

    def motion_enabled(self) -> bool:
        return motion.enabled(self.service.settings.animations)

    def _place_pill(self, *, animated: bool) -> None:
        pill = getattr(self, "nav_pill", None)
        row = getattr(self, "nav_rows", {}).get(self._current) if pill is not None else None
        if pill is None or row is None:
            return
        self._sidebar_layout.activate()
        target = row.geometry()
        if animated and pill.isVisible() and pill.geometry() != target and self.motion_enabled():
            animate.slide_to(pill, target)
            return
        animate.stop_slide(pill)
        pill.setGeometry(target)
        pill.show()
        pill.lower()

    @property
    def current_page(self) -> str:
        return self._current

    def page(self, page_id: str) -> Page | None:
        return self._pages.get(page_id)

    def go(self, page_id: str) -> None:
        page_id = nav.valid_page(page_id)
        if page_id == self._current:
            page = self._pages[page_id]
            page.on_show()
            return
        if hasattr(self, "backdrop"):
            self.backdrop.set_page(page_id)
        previous = self._current
        if previous:
            animate.cancel_fade(self._pages[previous])
            self._pages[previous].on_hide()
        page = self._pages.get(page_id)
        if page is None:
            page = build_page(page_id, self.ctx)
            hover.install_tree(page, self.motion_enabled)
            self._pages[page_id] = page
            self.stack.addWidget(page)
            self._apply_responsive_layout()
        self.stack.setCurrentWidget(page)
        self._current = page_id
        self.nav_buttons[page_id].setChecked(True)
        self._place_pill(animated=bool(previous))
        if previous and self.motion_enabled():
            animate.fade_in(page)
        page.on_show()
        self.page_changed.emit(page_id)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasText() or event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        data = event.mimeData()
        text = "\n".join(u.toString() for u in data.urls()) if data.hasUrls() else data.text()
        found = links.parse_many(text)
        songs = [p.raw for p in found if p.kind == "video"]
        lists = [p.raw for p in found if p.kind in ("playlist", "album")]
        if songs:
            added = sum(1 for r in self.service.add_inputs(songs) if r.ok and r.created)
            self.notify(f"{added} added to the queue")
        if lists:
            self.go("search")
            self.page("search").import_list(lists[0])
        if not songs and not lists:
            self.notify("Drop a YouTube video, playlist or album link. Audio files cannot be dropped yet.")
        event.acceptProposedAction()

    def notify(self, text: str, timeout_ms: int = 5000) -> None:
        self.statusBar().showMessage(text, timeout_ms)

    def refresh_status(self, *_args) -> None:
        status = self.service.status()
        line = fmt.status_line(status)
        message = tray_message(self._last_status, status)
        self._last_status = status
        if message and self.tray is not None:
            self.tray.showMessage(APP_NAME, message)
        if self._mini is not None:
            self._mini.queue.setText(line)
        self.status_label.setText(line)
        summary = status.summary()
        self.queue_summary.setText(f"QUEUE\n{summary}")
        self.queue_summary.setAccessibleName(f"Queue summary. {summary}")
        queue_count = status.running + status.waiting
        queue_badge = self.nav_badges.get("queue")
        if queue_badge is not None:
            queue_badge.setText(str(queue_count))
            queue_badge.setVisible(queue_count > 0)
        self.nav_buttons["queue"].setAccessibleName(f"Queue, {queue_count} active or waiting" if queue_count else "Queue")
        self.setWindowTitle(f"{APP_NAME}  -  {status.running} running" if status.running else APP_NAME)

    def show_mini(self) -> None:
        if self._mini is None:
            self._mini = MiniPlayer(self.player)
            self._mini.restore.connect(self.show_full)
        self._mini.queue.setText(self.status_label.text())
        self._mini.refresh()
        self._mini.show()
        self.hide()

    def show_full(self) -> None:
        self.show()
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        if self._mini is not None:
            self._mini.hide()

    def _tray_clicked(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.show_full()

    def _place_sidebar(self) -> None:
        right = self.service.settings.sidebar_side == "right"
        self._root_layout.setDirection(QBoxLayout.Direction.RightToLeft if right else QBoxLayout.Direction.LeftToRight)

    def _on_settings_changed(self, event) -> None:
        if "sidebar_side" in event.keys:
            self._place_sidebar()
        if {"sidebar_side", "density", "font_size"} & set(event.keys):
            QTimer.singleShot(0, self, lambda: self._place_pill(animated=False))
        if appearance.THEME_KEYS & set(event.keys):
            self.theme.refresh()
        if any(k.startswith("background_") for k in event.keys):
            self.backdrop.refresh()

    def _tint_nav(self) -> None:
        color = QApplication.palette().color(QPalette.ColorRole.WindowText).name()
        for page_id, button in self.nav_buttons.items():
            button.setIcon(navicons.icon(page_id, color))

    def changeEvent(self, event) -> None:
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange) and hasattr(self, "nav_buttons"):
            QTimer.singleShot(0, self._tint_nav)
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow() and self.theme.setting == "auto":
            self.theme.refresh()

    def _on_error(self, event) -> None:
        who = f"Song {event.job_id}: " if event.job_id is not None else ""
        self.notify(f"{who}{event.message}", 8000)

    def _ask_quit(self) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, APP_NAME,
                          "A song is still being processed.\n\nIf you quit now it stops, and continues the next time you open Utabako.",
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        box.button(QMessageBox.StandardButton.Yes).setText("Quit")
        box.button(QMessageBox.StandardButton.No).setText("Keep running")
        return box.exec() == QMessageBox.StandardButton.Yes

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.service.has_active_jobs() and not self._confirm_quit():
            event.ignore()
            return
        self.save_state()
        self.bridge.close()
        if self.tray is not None:
            self.tray.hide()
        self.player.release()
        self.tasks.wait(3000)
        super().closeEvent(event)

    def save_state(self) -> None:
        self._ui.page = self._current
        self._ui.maximized = self.isMaximized()
        self._ui.geometry = bytes(self.saveGeometry().toBase64().data()).decode("ascii")
        uistate.save(self._ui, self._state_path)
