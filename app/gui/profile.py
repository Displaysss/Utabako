from __future__ import annotations

import sys
import time
from pathlib import Path

HEAVY = ("app.core.pipeline", "httpx", "yt_dlp", "ytmusicapi", "pykakasi", "PIL", "torch", "stable_whisper", "PySide6.QtMultimedia")


def memory_mb() -> tuple[int, int] | None:
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                    (n, ctypes.c_size_t) for n in ("peak", "now", "a", "b", "c", "d", "e", "f")]

            get_process = ctypes.windll.kernel32.GetCurrentProcess
            get_process.restype = wintypes.HANDLE
            get_info = ctypes.windll.psapi.GetProcessMemoryInfo
            get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
            c = Counters(cb=ctypes.sizeof(Counters))
            if not get_info(get_process(), ctypes.byref(c), c.cb):
                return None
            return c.now >> 20, c.peak >> 20
        with open("/proc/self/status", encoding="ascii") as fh:
            values = dict(line.split(":", 1) for line in fh)
        return int(values["VmRSS"].split()[0]) >> 10, int(values["VmHWM"].split()[0]) >> 10
    except (OSError, KeyError, ValueError, AttributeError):
        return None


def report(label: str, start: float) -> None:
    mem = memory_mb()
    text = f"{mem[0]} MB (peak {mem[1]} MB)" if mem else "memory unknown"
    loaded = ", ".join(m for m in HEAVY if m in sys.modules) or "none"
    print(f"{label:16} {time.perf_counter() - start:7.1f} s  {text}  loaded: {loaded}", flush=True)


def main() -> int:
    start = time.perf_counter()
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from app.core.service import CoreService
    from app.gui import nav
    from app.gui.theme.manager import ThemeManager
    from app.gui.window import MainWindow

    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Utabako.Utabako")
    app.setWindowIcon(QIcon(str(Path(__file__).parent / "assets" / "utabako.ico")))
    service = CoreService()
    service.open()
    try:
        theme = ThemeManager(app, service)
        theme.apply()
        window = MainWindow(service, theme=theme)
        window.show()
        app.processEvents()
        report("window shown", start)
        service.start()

        def browse() -> None:
            report("idle", start)
            for page in nav.PAGES:
                window.go(page.id)
                app.processEvents()
            QTimer.singleShot(5000, lambda: report("after browsing", start))

        QTimer.singleShot(5000, browse)
        print("Wait for 'after browsing', then run a full queue and close the window.", flush=True)
        code = app.exec()
        report("on close", start)
        return code
    finally:
        service.close()


if __name__ == "__main__":
    sys.exit(main())
