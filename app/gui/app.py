from __future__ import annotations

import logging
import sys
from pathlib import Path

from app import APP_NAME

log = logging.getLogger(__name__)

MISSING_QT = ("PySide6 is not installed, so the window cannot open.\n"
              "Install it with:   pip install PySide6-Essentials\n"
              "(the terminal commands keep working without it)")


def qt_available() -> bool:
    try:
        import PySide6
    except ImportError:
        return False
    return True


_STYLE_WARNINGS = ("could not parse", "unknown property", "unknown pseudo", "unknown sub-control", "invalid property", "stylesheet")


class _StyleWatch:

    def __init__(self) -> None:
        self.lines: list[str] = []
        self._previous = None

    def start(self) -> None:
        from PySide6.QtCore import qInstallMessageHandler

        def handler(mode, context, message):
            if any(w in message.lower() for w in _STYLE_WARNINGS):
                self.lines.append(message)
            if self._previous is not None:
                self._previous(mode, context, message)
            else:
                print(message, file=sys.stderr)

        self._previous = qInstallMessageHandler(handler)

    def stop(self) -> None:
        from PySide6.QtCore import qInstallMessageHandler

        qInstallMessageHandler(self._previous)


def run_gui(*, smoke: bool = False, page: str | None = None, start_queue: bool = True, service=None, argv: list[str] | None = None) -> int:
    if not qt_available():
        print(MISSING_QT, file=sys.stderr)
        return 1
    from PySide6.QtWidgets import QApplication

    from app.core import phonelink
    from app.core.service import CoreService
    from app.gui import nav
    from app.gui.theme.manager import ThemeManager
    from PySide6.QtGui import QIcon

    from app.gui.window import MainWindow

    app = QApplication.instance() or QApplication(argv if argv is not None else sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Utabako.Utabako")
    app.setWindowIcon(QIcon(str(Path(__file__).parent / "assets" / "utabako.ico")))
    own_service = service is None
    svc = service or CoreService()
    svc.open()
    watch = _StyleWatch() if smoke else None
    try:
        if watch:
            watch.start()
        theme = ThemeManager(app, svc)
        theme.apply()
        window = MainWindow(svc, start_page=page, theme=theme)
        if smoke:
            return _smoke(app, window, theme, watch)
        window.show()
        link = phonelink.shared(svc)
        if link.enabled:
            try:
                link.start()
            except OSError as exc:
                window.notify(f"The iPhone link could not start: {exc}", 10000)
        if start_queue:
            if not svc.start():
                window.notify(f"The queue is run by another Utabako ({svc.busy_reason}). Songs you add are saved and run there.", 10000)
            window.refresh_status()
        return app.exec()
    finally:
        if watch:
            watch.stop()
        phonelink.shared(svc).stop()
        if own_service:
            svc.close()


def _smoke(app, window, theme, watch: "_StyleWatch") -> int:
    from app.gui import nav

    for p in nav.PAGES:
        window.go(p.id)
        app.processEvents()
    settings_page = window.page("settings")
    if settings_page is not None:
        settings_page.show_tab("appearance")
        app.processEvents()
        settings_page.show_tab("general")
    built = sorted(pid for pid in nav.page_ids() if window.page(pid) is not None)
    shown = theme.current_mode
    if theme.theme is None:
        print("gui smoke test FAILED: the theme could not be applied (see the log)", file=sys.stderr)
        return 1
    for mode in ("light", "dark"):
        theme.apply(mode=mode)
        app.processEvents()
    theme.apply()
    window.save_state()
    window.bridge.close()
    window.tasks.wait(3000)
    if watch.lines:
        print("gui smoke test FAILED: Qt could not use the style sheet:", file=sys.stderr)
        for line in watch.lines:
            print(f"  {line}", file=sys.stderr)
        return 1
    print(f"gui smoke test ok: Qt window built, pages opened: {', '.join(built)}; theme {shown} applied, "
          f"both looks checked without a Qt warning")
    return 0
