import os
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QThread
    from PySide6.QtWidgets import QApplication, QLabel
    from PySide6.QtWidgets import QWidget as QWidgetType
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

from app.core import cache as cache_mod
from app.core import settings as settings_mod
from app.core.download.tools import ToolInfo
from app.core.events import ErrorEvent, EventBus, JobProgress, JobStateChanged, LyricsFound, SettingsChanged
from app.core.models import JobState, TrackMeta
from app.core.service import CoreService
from tests.helpers import TempHome


def pump(app, until=lambda: False, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.005)
    app.processEvents()
    return until()


def ok_runner(job, ctx):
    ctx.set_meta(TrackMeta(title="Senbonzakura", artists=["Kurousa-P"]))
    ctx.report("downloading", 50.0, "")
    ctx.set_state(JobState.TAGGING)
    return {"path": "x.mp3"}


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class QtCase(TempHome):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def tearDown(self):
        if HAVE_QT:
            from PySide6.QtGui import QPalette

            self.app.setStyleSheet("")
            self.app.setPalette(QPalette())
        super().tearDown()

    def make_service(self, runner=ok_runner) -> CoreService:
        s = settings_mod.Settings(output_dir=str(Path(self.home) / "music"))
        svc = CoreService(s, cache=cache_mod.Cache(":memory:"), runner=runner, lock_path=Path(self.home) / "q.lock",
                          persist_settings=False, retry_base=0.01)
        svc.open()
        self.addCleanup(svc.close)
        return svc


class SharedComponentsTest(QtCase):
    def test_surface_helper_uses_the_shared_panel_contract(self):
        from PySide6.QtWidgets import QFrame
        from app.gui.pages.base import surface

        frame = surface(QFrame())
        self.assertIs(frame.property("panel"), True)
        self.assertEqual(frame.styleSheet(), "")

    def test_button_helpers_set_semantic_variants(self):
        from PySide6.QtWidgets import QPushButton
        from app.gui.pages.base import primary, secondary

        main = primary(QPushButton("Go"))
        support = secondary(QPushButton("Cancel"))
        self.assertEqual(main.property("variant"), "primary")
        self.assertEqual(support.property("variant"), "secondary")

    def test_shared_input_helpers_set_accessible_names_and_minimum_sizes(self):
        from PySide6.QtWidgets import QLineEdit, QPlainTextEdit
        from app.gui.pages.base import line_input, multiline_input

        single = line_input(QLineEdit(), accessible_name="Song search")
        multi = multiline_input(QPlainTextEdit(), accessible_name="Activity log")
        self.assertEqual(single.accessibleName(), "Song search")
        self.assertEqual(multi.accessibleName(), "Activity log")
        self.assertGreaterEqual(single.minimumHeight(), 38)
        self.assertGreaterEqual(multi.minimumHeight(), 88)
        self.assertEqual(single.styleSheet(), "")
        self.assertEqual(multi.styleSheet(), "")

    def test_search_page_uses_semantic_shared_input_roles(self):
        from app.gui.pages.search import SearchPage
        from app.gui.context import AppContext
        from unittest import mock

        ctx = mock.Mock(spec=AppContext)
        page = SearchPage(ctx)
        self.assertEqual(page.input.property("fieldRole"), "search")
        self.assertEqual(page.log.property("fieldRole"), "log")
        self.assertEqual(page.input.accessibleName(), "Song name or YouTube link")
        self.assertEqual(page.log.accessibleName(), "Search activity log")

    def test_page_header_has_title_and_optional_subtitle(self):
        from app.gui.pages.base import page_header

        header = page_header("Queue", "Current downloads")
        self.assertEqual(header.objectName(), "pageHeader")
        labels = {label.objectName(): label.text() for label in header.findChildren(QLabel)}
        self.assertEqual(labels.get("pageHeading"), "Queue")
        self.assertEqual(labels.get("pageSubtitle"), "Current downloads")
        self.assertEqual(len(page_header("Queue").findChildren(QLabel)), 1)

    def test_media_artwork_has_placeholder_and_accepts_pixmap(self):
        from PySide6.QtGui import QColor, QPixmap
        from app.gui.widgets import MediaArtwork

        artwork = MediaArtwork(72)
        self.assertEqual(artwork.size().width(), 72)
        self.assertFalse(artwork.has_artwork)
        self.assertEqual(artwork.text(), "♪")
        pixmap = QPixmap(120, 80)
        pixmap.fill(QColor("#336699"))
        artwork.set_artwork(pixmap)
        self.assertTrue(artwork.has_artwork)
        self.assertEqual(artwork.property("mediaPlaceholder"), False)
        artwork.set_artwork(None)
        self.assertFalse(artwork.has_artwork)
        self.assertEqual(artwork.property("mediaPlaceholder"), True)

    def test_media_card_updates_metadata_and_accessible_name(self):
        from app.gui.widgets import MediaCard

        card = MediaCard("Song", "Artist", "Album · 2026")
        self.assertEqual(card.title_label.text(), "Song")
        self.assertEqual(card.artist_label.text(), "Artist")
        self.assertEqual(card.detail_label.text(), "Album · 2026")
        self.assertEqual(card.accessibleName(), "Song — Artist — Album · 2026")
        card.set_metadata("New song")
        self.assertEqual(card.accessibleName(), "New song")
        self.assertFalse(card.artist_label.isVisible())
        self.assertFalse(card.detail_label.isVisible())


class BridgeTest(QtCase):
    def setUp(self):
        super().setUp()
        from app.gui.bridge import EventBridge

        self.bus = EventBus()
        self.bridge = EventBridge(self.bus, flush_ms=10)
        self.got = []
        for name in ("job_progress", "job_state_changed", "lyrics_found", "error", "settings_changed"):
            getattr(self.bridge, name).connect(lambda e, n=name: self.got.append((n, e)))
        self.changed = []
        self.bridge.queue_changed.connect(lambda: self.changed.append(1))
        self.addCleanup(self.bridge.close)

    def test_events_from_another_thread_arrive_on_the_gui_thread(self):
        where = []
        self.bridge.job_state_changed.connect(lambda e: where.append(QThread.currentThread()))
        t = threading.Thread(target=lambda: self.bus.publish(JobStateChanged(1, "queued", "downloading")))
        t.start()
        t.join()
        self.assertTrue(pump(self.app, lambda: bool(where)))
        self.assertIs(where[0], self.app.thread())
        self.assertEqual(self.changed, [1])

    def test_progress_is_coalesced_per_job(self):
        for i in range(1, 101):
            self.bus.publish(JobProgress(1, "downloading", float(i)))
        self.bus.publish(JobProgress(2, "downloading", 5.0))
        self.assertEqual(self.bridge.flush(), 2)
        got = {e.job_id: e.percent for n, e in self.got if n == "job_progress"}
        self.assertEqual(got, {1: 100.0, 2: 5.0})

    def test_state_changes_are_never_dropped_and_keep_their_order(self):
        self.bus.publish(JobProgress(1, "downloading", 10.0))
        self.bus.publish(JobStateChanged(1, "downloading", "tagging"))
        self.bus.publish(JobProgress(1, "tagging", 20.0))
        self.bus.publish(JobStateChanged(1, "tagging", "done"))
        self.bridge.flush()
        kinds = [(n, getattr(e, "percent", None) or getattr(e, "new", None)) for n, e in self.got]
        self.assertEqual(kinds, [("job_progress", 10.0), ("job_state_changed", "tagging"),
                                 ("job_progress", 20.0), ("job_state_changed", "done")])
        self.assertEqual(self.changed, [1])

    def test_other_events_have_their_signals(self):
        self.bus.publish(LyricsFound(1, "LRCLIB", True))
        self.bus.publish(ErrorEvent(1, "boom"))
        self.bus.publish(SettingsChanged(("theme",)))
        self.bridge.flush()
        self.assertEqual([n for n, _ in self.got], ["lyrics_found", "error", "settings_changed"])
        self.assertEqual(self.changed, [])

    def test_no_timer_runs_when_idle(self):
        self.assertFalse(self.bridge.timer_active)
        self.bus.publish(JobStateChanged(1, "", "queued"))
        self.assertTrue(pump(self.app, lambda: bool(self.got)))
        self.assertTrue(pump(self.app, lambda: not self.bridge.timer_active))
        self.got.clear()
        time.sleep(0.05)
        self.app.processEvents()
        self.assertEqual(self.got, [])
        self.assertFalse(self.bridge.timer_active)

    def test_burst_after_burst(self):
        for n in range(3):
            self.bus.publish(JobStateChanged(n, "", "queued"))
            self.assertTrue(pump(self.app, lambda n=n: len(self.got) == n + 1))

    def test_close_stops_delivery(self):
        self.bridge.close()
        self.bus.publish(JobStateChanged(1, "", "queued"))
        self.bridge.flush()
        pump(self.app, timeout=0.1)
        self.assertEqual(self.got, [])


class TaskRunnerTest(QtCase):
    def setUp(self):
        super().setUp()
        from app.gui.tasks import TaskRunner

        self.tasks = TaskRunner()
        self.addCleanup(self.tasks.wait)

    def test_result_comes_back_on_the_gui_thread(self):
        got = []
        self.tasks.submit(lambda: threading.current_thread().name, lambda v: got.append((v, QThread.currentThread())))
        self.assertTrue(pump(self.app, lambda: bool(got)))
        self.assertIsNot(got[0][0], "MainThread")
        self.assertIs(got[0][1], self.app.thread())

    def test_exception_goes_to_on_error(self):
        errors = []
        self.tasks.submit(lambda: 1 / 0, on_error=errors.append)
        self.assertTrue(pump(self.app, lambda: bool(errors)))
        self.assertIsInstance(errors[0], ZeroDivisionError)

    def test_cancelled_task_calls_nobody(self):
        gate, got = threading.Event(), []
        h = self.tasks.submit(lambda: gate.wait(5) and 1, got.append)
        h.cancel()
        gate.set()
        pump(self.app, lambda: self.tasks.pending == 0)
        self.assertEqual(got, [])

    def test_function_can_see_the_cancel_flag(self):
        seen = []
        h = self.tasks.submit(lambda flag: seen.append(flag.wait(2)), wants_cancel=True)
        h.cancel()
        self.assertTrue(pump(self.app, lambda: bool(seen)))
        self.assertEqual(seen, [True])

    def test_a_broken_callback_does_not_stop_the_next_one(self):
        got = []
        self.tasks.submit(lambda: 1, lambda v: 1 / 0)
        self.tasks.submit(lambda: 2, got.append)
        with self.assertLogs("app.gui.tasks", level="ERROR"):
            self.assertTrue(pump(self.app, lambda: bool(got)))


class WindowTest(QtCase):
    def make_window(self, service=None, **kw):
        from app.gui.window import MainWindow

        svc = service or self.make_service()
        kw.setdefault("state_path", Path(self.home) / "ui_state.json")
        win = MainWindow(svc, **kw)
        self.addCleanup(lambda: (win.bridge.close(), win.tasks.wait(2000), win.deleteLater()))
        return svc, win

    def test_opens_on_the_search_page_and_builds_pages_lazily(self):
        _, win = self.make_window()
        self.assertEqual(win.current_page, "search")
        self.assertIsNotNone(win.page("search"))
        for other in ("discover", "queue", "library", "settings"):
            self.assertIsNone(win.page(other))
        self.assertTrue(win.nav_buttons["search"].isChecked())

    def test_navigation(self):
        _, win = self.make_window()
        seen = []
        win.page_changed.connect(seen.append)
        win.go("queue")
        self.assertEqual(win.stack.currentWidget(), win.page("queue"))
        self.assertTrue(win.nav_buttons["queue"].isChecked())
        win.go("discover")
        self.assertEqual(win.page("discover").page_id, "discover")
        win.nav_buttons["library"].click()
        self.assertEqual(win.current_page, "library")
        win.go("nonsense")
        self.assertEqual(win.current_page, "search")
        self.assertEqual(seen, ["queue", "discover", "library", "search"])

    def test_keyboard_shortcuts_switch_pages(self):
        from PySide6.QtGui import QShortcut

        svc, win = self.make_window()
        shortcuts = {s.key().toString(): s for s in win.findChildren(QShortcut)}
        self.assertEqual({f"Ctrl+{i}" for i in range(1, 6)} | {"Ctrl+Tab", "Ctrl+Shift+Tab", "Ctrl+M"}, set(shortcuts))
        with mock.patch.object(svc, "tool_report", return_value={"ffmpeg": ToolInfo("ffmpeg"), "js_runtime": ToolInfo("deno"), "yt_dlp": None}):
            shortcuts["Ctrl+3"].activated.emit()
            self.assertEqual(win.current_page, "queue")
            shortcuts["Ctrl+Tab"].activated.emit()
            self.assertEqual(win.current_page, "library")
            shortcuts["Ctrl+Shift+Tab"].activated.emit()
            shortcuts["Ctrl+Shift+Tab"].activated.emit()
            self.assertEqual(win.current_page, "discover")
            shortcuts["Ctrl+5"].activated.emit()
            self.assertEqual(win.current_page, "settings")

    def test_page_and_geometry_are_remembered(self):
        svc, win = self.make_window()
        win.go("library")
        win.resize(1000, 700)
        win.show()
        win.close()
        _, again = self.make_window(svc)
        self.assertEqual(again.current_page, "library")

    def test_start_page_argument_beats_the_saved_one(self):
        svc, win = self.make_window()
        win.go("library")
        win.close()
        _, again = self.make_window(svc, start_page="queue")
        self.assertEqual(again.current_page, "queue")

    def test_quick_add_runs_through_the_queue_and_shows_in_the_queue_page(self):
        svc, win = self.make_window()
        svc.start()
        win.go("queue")
        win.show()
        queue_page = win.page("queue")
        self.assertFalse(queue_page.empty_label.isHidden())
        win.go("search")
        search = win.page("search")
        search.input.setText("Kurousa-P - Senbonzakura")
        results = search.add_current()
        self.assertTrue(results[0].created)
        self.assertEqual(search.input.text(), "")
        self.assertIn("added to the queue", search.log.toPlainText())
        svc.queue.wait_idle(10)
        win.go("queue")
        self.assertTrue(pump(self.app, lambda: queue_page.table.rowCount() == 1 and queue_page.table.item(0, 2).text() == "Done"))
        self.assertIn("Senbonzakura", queue_page.table.item(0, 1).text())
        self.assertTrue(queue_page.empty_label.isHidden())

    def test_a_refused_input_is_explained_not_queued(self):
        svc, win = self.make_window()
        search = win.page("search")
        search.input.setText("https://www.youtube.com/playlist?list=PLabcdefghijk123456")
        search.add_current()
        self.assertIn("not added", search.log.toPlainText())
        self.assertEqual(svc.jobs(), [])
        self.assertEqual(search.input.text(), "https://www.youtube.com/playlist?list=PLabcdefghijk123456")

    def test_queue_page_follows_events_live(self):
        def finishing(job, ctx):
            ctx.set_meta(TrackMeta(title="Done Song", artists=["A"]))
            ctx.report("downloading", 10.0, "")
            return {"path": "x.mp3"}

        svc, win = self.make_window(self.make_service(finishing))
        win.go("queue")
        win.show()
        page = win.page("queue")
        svc.start()
        svc.add_inputs(["a - b"])
        self.assertTrue(pump(self.app, lambda: page.table.rowCount() == 1 and page.table.item(0, 2).text() == "Done"))
        self.assertIn("Done Song", page.table.item(0, 1).text())
        self.assertEqual(win.queue_summary.text(), "QUEUE\nQueue idle")

    def test_hidden_queue_page_catches_up_when_shown(self):
        svc, win = self.make_window()
        win.go("queue")
        page = win.page("queue")
        win.go("search")
        svc.add_inputs(["a - b"])
        svc.bus.publish(JobStateChanged(1, "", "queued"))
        pump(self.app, timeout=0.2)
        self.assertEqual(page.table.rowCount(), 0)
        win.go("queue")
        win.show()
        win.go("queue")
        self.assertEqual(page.table.rowCount(), 1)

    def test_queue_page_buttons(self):
        svc, win = self.make_window()
        win.show()
        win.go("queue")
        page = win.page("queue")
        job = svc.add_inputs(["a - b"])[0].job
        page.reload()
        self.assertEqual(page.table.rowCount(), 1)
        page.table.selectRow(0)
        self.assertTrue(page.cancel_button.isEnabled())
        self.assertFalse(page.remove_button.isEnabled())
        page.cancel_button.click()
        self.assertEqual(svc.job(job.id).state, "cancelled")
        page.table.selectRow(0)
        self.assertTrue(page.retry_button.isEnabled() and page.remove_button.isEnabled())
        page.retry_button.click()
        self.assertEqual(svc.job(job.id).state, "queued")
        page.cancel_button.click()
        page.table.selectRow(0)
        page.remove_button.click()
        self.assertEqual(page.table.rowCount(), 0)
        self.assertFalse(page.empty_label.isHidden())

    def test_pause_button_pauses_the_queue(self):
        svc, win = self.make_window()
        win.go("queue")
        page = win.page("queue")
        page.pause_button.click()
        self.assertTrue(svc.paused)
        self.assertEqual(page.pause_button.text(), "Resume")
        page.pause_button.click()
        self.assertFalse(svc.paused)

    def test_status_line_and_title_follow_the_queue(self):
        gate, started = threading.Event(), threading.Event()

        def slow(job, ctx):
            started.set()
            gate.wait(10)
            return {}

        svc, win = self.make_window(self.make_service(slow))
        self.addCleanup(gate.set)
        svc.start()
        svc.add_inputs(["a - b"])
        self.assertTrue(started.wait(5))
        self.assertTrue(pump(self.app, lambda: "1 running" in win.status_label.text()))
        self.assertIn("1 running", win.windowTitle())
        gate.set()
        self.assertTrue(pump(self.app, lambda: win.windowTitle() == "Utabako"))
        self.assertEqual(win.queue_summary.text(), "QUEUE\nQueue idle")

    def test_errors_show_in_the_status_bar(self):
        svc, win = self.make_window()
        svc.bus.publish(ErrorEvent(7, "no network"))
        self.assertTrue(pump(self.app, lambda: "no network" in win.statusBar().currentMessage()))
        self.assertIn("Song 7", win.statusBar().currentMessage())

    def test_closing_with_a_running_song_asks_first(self):
        gate, started = threading.Event(), threading.Event()

        def slow(job, ctx):
            started.set()
            gate.wait(10)
            return {}

        asked = []
        answers = iter([False, True])
        svc = self.make_service(slow)
        _, win = self.make_window(svc, confirm_quit=lambda: asked.append(1) or next(answers))
        self.addCleanup(gate.set)
        win.show()
        svc.start()
        svc.add_inputs(["a - b"])
        self.assertTrue(started.wait(5))
        self.assertFalse(win.close())
        self.assertTrue(win.isVisible())
        self.assertTrue(win.close())
        self.assertEqual(len(asked), 2)

    def test_closing_an_idle_window_does_not_ask(self):
        svc, win = self.make_window(confirm_quit=lambda: self.fail("asked although nothing runs"))
        win.show()
        self.assertTrue(win.close())

    def test_settings_page_reads_the_tools_in_the_background(self):
        svc, win = self.make_window()
        report = {"ffmpeg": ToolInfo("ffmpeg", "/bin/ffmpeg", "7.0", on_path=True), "js_runtime": ToolInfo("deno"), "yt_dlp": "2025.1.1"}
        with mock.patch.object(svc, "tool_report", return_value=report):
            win.go("settings")
            page = win.page("settings")
            self.assertTrue(pump(self.app, lambda: "ffmpeg: 7.0" in page.tools_label.text()))
        self.assertIn("JavaScript runtime: not found", page.tools_label.text())
        self.assertIn("yt-dlp: 2025.1.1", page.tools_label.text())

    def test_settings_change_updates_the_output_folder_label(self):
        svc, win = self.make_window()
        with mock.patch.object(svc, "tool_report", return_value={"ffmpeg": ToolInfo("ffmpeg"), "js_runtime": ToolInfo("deno"), "yt_dlp": None}):
            win.go("settings")
        page = win.page("settings")
        new = str(Path(self.home) / "elsewhere")
        svc.update_settings(output_dir=new)
        self.assertTrue(pump(self.app, lambda: page.out_label.text() == str(Path(new))))

    def test_every_page_builds(self):
        from app.gui import nav

        svc, win = self.make_window()
        with mock.patch.object(svc, "tool_report", return_value={"ffmpeg": ToolInfo("ffmpeg"), "js_runtime": ToolInfo("deno"), "yt_dlp": None}):
            for p in nav.PAGES:
                win.go(p.id)
                self.assertEqual(win.page(p.id).objectName(), f"page_{p.id}")


STYLE_WORDS = ("could not parse", "unknown property", "unknown pseudo", "unknown sub-control", "invalid property", "stylesheet")


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class ThemeCase(QtCase):
    def setUp(self):
        super().setUp()
        from PySide6.QtCore import qInstallMessageHandler

        self.warnings = []
        self._previous = qInstallMessageHandler(lambda mode, ctx, msg: self.warnings.append(msg) if any(w in msg.lower() for w in STYLE_WORDS) else None)
        self.addCleanup(qInstallMessageHandler, self._previous)

    def make(self, theme="dark"):
        from app.gui.theme.manager import ThemeManager

        svc = self.make_service()
        svc.update_settings(theme=theme)
        return svc, ThemeManager(self.app, svc)

    def window_color(self):
        from PySide6.QtGui import QPalette

        return self.app.palette().color(QPalette.ColorRole.Window).name()


class ThemeManagerTest(ThemeCase):
    def test_apply_sets_palette_font_and_style_sheet(self):
        _svc, tm = self.make("dark")
        self.assertTrue(tm.apply())
        self.assertEqual(self.window_color(), "#0a0f1e")
        self.assertIn("#0a0f1e", self.app.styleSheet())
        self.assertEqual(self.app.font().pixelSize(), 14)
        self.assertEqual(tm.current_mode, "dark")

    def test_light_setting_gives_the_light_look(self):
        _svc, tm = self.make("light")
        tm.apply()
        self.assertEqual(self.window_color(), "#e9f2f6")
        self.assertEqual(tm.current_mode, "light")

    def test_applying_the_same_theme_again_changes_nothing(self):
        _svc, tm = self.make()
        self.assertTrue(tm.apply())
        seen = []
        tm.theme_changed.connect(seen.append)
        self.assertFalse(tm.apply())
        self.assertEqual(seen, [])
        self.assertTrue(tm.apply(force=True))

    def test_set_mode_saves_applies_and_announces(self):
        svc, tm = self.make("dark")
        tm.apply()
        seen = []
        tm.theme_changed.connect(seen.append)
        tm.set_mode("light")
        self.assertEqual(svc.settings.theme, "light")
        self.assertEqual(self.window_color(), "#e9f2f6")
        self.assertEqual(seen, ["light"])
        with self.assertRaises(ValueError):
            tm.set_mode("neon")

    def test_system_follows_what_the_system_says(self):
        from app.gui.theme.manager import ThemeManager

        _svc, tm = self.make("system")
        with mock.patch.object(ThemeManager, "_system_mode", return_value="light"):
            tm.apply()
        self.assertEqual(tm.current_mode, "light")
        with mock.patch.object(ThemeManager, "_system_mode", return_value="dark"):
            tm._system_scheme_changed()
        self.assertEqual(tm.current_mode, "dark")
        self.assertEqual(self.window_color(), "#0a0f1e")

    def test_a_forced_mode_is_not_saved(self):
        svc, tm = self.make("dark")
        tm.apply(mode="light")
        self.assertEqual(self.window_color(), "#e9f2f6")
        self.assertEqual(svc.settings.theme, "dark")

    def test_a_broken_theme_never_raises_and_keeps_the_old_look(self):
        _svc, tm = self.make("dark")
        tm.apply()
        before = self.app.styleSheet()
        with mock.patch("app.gui.theme.engine.stylesheet", side_effect=RuntimeError("boom")):
            self.assertFalse(tm.apply(mode="light"))
        self.assertEqual(self.app.styleSheet(), before)
        self.assertTrue(tm.apply(mode="light"))

    def test_qt_accepts_both_style_sheets_without_a_warning(self):
        win = self.make_window_with_theme()
        for mode in ("light", "dark", "light"):
            win.theme.apply(mode=mode)
            self.app.processEvents()
        self.assertEqual(self.warnings, [])

    def make_window_with_theme(self):
        from app.gui import nav
        from app.gui.theme.manager import ThemeManager
        from app.gui.window import MainWindow

        svc = self.make_service()
        tm = ThemeManager(self.app, svc)
        tm.apply()
        win = MainWindow(svc, state_path=Path(self.home) / "ui_state.json", restore_geometry=False, theme=tm)
        self.addCleanup(win.close)
        with mock.patch.object(svc, "tool_report", return_value={"ffmpeg": ToolInfo("ffmpeg"), "js_runtime": ToolInfo("deno"), "yt_dlp": None}):
            for p in nav.PAGES:
                win.go(p.id)
        win.show()
        self.app.processEvents()
        return win

    def test_the_switch_changes_the_look_and_the_setting(self):
        win = self.make_window_with_theme()
        self.assertEqual(win.theme_switch.mode, "dark")
        win.theme_switch.buttons["light"].click()
        self.assertEqual(win.service.settings.theme, "light")
        self.assertEqual(self.window_color(), "#e9f2f6")
        self.assertEqual(win.theme_switch.mode, "light")

    def test_a_settings_change_from_elsewhere_reaches_the_window(self):
        win = self.make_window_with_theme()
        win.service.update_settings(theme="light")
        self.assertTrue(pump(self.app, lambda: self.window_color() == "#e9f2f6"))
        self.assertEqual(win.theme_switch.mode, "light")

    def test_widgets_carry_the_names_the_style_sheet_looks_for(self):
        win = self.make_window_with_theme()
        heading = win.page("queue").findChildren(type(win.status_label), "pageHeading")
        self.assertEqual(len(heading), 1)
        self.assertEqual(win.page("search").add_button.property("variant"), "primary")
        self.assertEqual(win.page("queue").empty_label.property("role"), "muted")
        self.assertEqual(win.nav_buttons["queue"].objectName(), "navButton")

    def test_no_widget_keeps_its_own_style_sheet(self):
        win = self.make_window_with_theme()
        from PySide6.QtWidgets import QWidget

        own = [w.objectName() or type(w).__name__ for w in win.findChildren(QWidget) if w.styleSheet()]
        self.assertEqual(own, [])


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class BackdropTest(QtCase):
    def make_window(self):
        from app.gui.window import MainWindow

        svc = self.make_service()
        win = MainWindow(svc, state_path=Path(self.home) / "ui_state.json", restore_geometry=False)
        self.addCleanup(win.close)
        win.show()
        return svc, win

    def photo(self):
        from PIL import Image

        p = Path(self.home) / "photo.png"
        Image.new("RGB", (400, 300), (20, 120, 200)).save(p)
        return str(p)

    def test_the_design_gradient_is_painted_at_start(self):
        _svc, win = self.make_window()
        self.assertTrue(pump(self.app, lambda: win.centralWidget().has_picture))
        self.assertEqual(win.backdrop.shown[0].image, "")

    def test_the_switch_makes_the_other_background(self):
        _svc, win = self.make_window()
        pump(self.app, lambda: win.centralWidget().has_picture)
        win.theme.set_mode("light")
        self.assertTrue(pump(self.app, lambda: win.backdrop.shown is not None and win.backdrop.shown[0].mode == "light"))

    def test_a_picture_setting_is_used_and_a_bad_one_falls_back(self):
        svc, win = self.make_window()
        pump(self.app, lambda: win.centralWidget().has_picture)
        svc.update_settings(background_image=self.photo())
        self.assertTrue(pump(self.app, lambda: win.backdrop.shown is not None and win.backdrop.shown[0].image != ""))
        svc.update_settings(background_image=str(Path(self.home) / "gone.png"))
        self.assertTrue(pump(self.app, lambda: win.backdrop.shown is not None and win.backdrop.shown[0].image == ""))
        self.assertTrue(win.centralWidget().has_picture)

    def test_resizing_makes_a_new_picture_only_when_the_size_class_changes_and_no_timer_idles(self):
        _svc, win = self.make_window()
        pump(self.app, lambda: win.backdrop.shown is not None)
        before = win.backdrop.shown
        win.resize(win.width() + 3, win.height() + 3)
        pump(self.app, lambda: False, timeout=0.6)
        self.assertEqual(win.backdrop.shown[0], before[0])
        self.assertFalse(win.backdrop._timer.isActive())
        win.resize(1500, 900)
        self.assertTrue(pump(self.app, lambda: win.backdrop.shown[1] != before[1]))


class AppearanceThemeTest(ThemeCase):

    def make_clock(self, svc, hour):
        import datetime as dt

        from app.gui.theme.manager import ThemeManager

        self.clock = dt.datetime(2026, 12, 20, hour, 30)
        return ThemeManager(self.app, svc, now=lambda: self.clock)

    def test_accent_opacity_and_size_reach_the_style_sheet_and_the_font(self):
        svc, tm = self.make("dark")
        tm.apply()
        before = self.app.styleSheet()
        svc.update_settings(accent="#ff78aa", panel_opacity=0.9, font_size=17)
        self.assertTrue(tm.refresh())
        self.assertNotEqual(self.app.styleSheet(), before)
        self.assertIn("#ff78aa", self.app.styleSheet())
        self.assertEqual(self.app.font().pixelSize(), 17)
        self.assertEqual(tm.theme.colors["panel"].a, 0.9)

    def test_a_preset_changes_the_mode_and_the_accent_together(self):
        from app.gui.theme import appearance

        svc, tm = self.make("dark")
        tm.apply()
        svc.update_settings(**appearance.preset_changes("paper"))
        tm.refresh()
        self.assertEqual(tm.current_mode, "light")
        self.assertEqual(self.window_color(), "#e9f2f6")

    def test_auto_follows_the_clock_and_arms_one_timer(self):
        svc, _tm = self.make("auto")
        tm = self.make_clock(svc, 12)
        tm.apply()
        self.assertEqual(tm.current_mode, "light")
        self.assertTrue(tm._auto_timer.isActive())
        self.assertAlmostEqual(tm._auto_timer.interval() / 1000, 6.5 * 3600 + 1, delta=2)
        self.clock = self.clock.replace(hour=19, minute=0, second=1)
        tm._auto_tick()
        self.assertEqual(tm.current_mode, "dark")

    def test_auto_at_night_is_dark_and_other_modes_have_no_timer(self):
        svc, _tm = self.make("auto")
        tm = self.make_clock(svc, 23)
        tm.apply()
        self.assertEqual(tm.current_mode, "dark")
        svc.update_settings(theme="light")
        tm.apply()
        self.assertFalse(tm._auto_timer.isActive())
        self.assertEqual(tm.current_mode, "light")

    def test_auto_hours_can_be_changed(self):
        svc, _tm = self.make("auto")
        svc.update_settings(auto_light_from=13, auto_dark_from=15)
        tm = self.make_clock(svc, 12)
        tm.apply()
        self.assertEqual(tm.current_mode, "dark")

    def test_the_installed_fonts_are_asked_once(self):
        _svc, tm = self.make()
        self.assertIs(tm.installed_families(), tm.installed_families())

    def test_qt_accepts_every_preset_and_font_without_a_warning(self):
        from app.gui.theme import appearance

        svc, tm = self.make("dark")
        for key in appearance.PRESET_KEYS:
            for font in ("inter", "rounded"):
                svc.update_settings(**appearance.preset_changes(key), font=font)
                tm.apply(force=True)
                self.app.processEvents()
        self.assertEqual(self.warnings, [])


class AppearancePanelTest(QtCase):
    def make_window(self):
        from app.gui.window import MainWindow

        svc = self.make_service()
        win = MainWindow(svc, state_path=Path(self.home) / "ui_state.json", restore_geometry=False)
        self.addCleanup(win.close)
        win.show()
        win.go("settings")
        page = win.page("settings")
        page.show_tab("appearance")
        return svc, win, page.appearance

    def test_the_tab_is_built_only_when_opened(self):
        from app.gui.window import MainWindow

        svc = self.make_service()
        win = MainWindow(svc, state_path=Path(self.home) / "ui_state.json", restore_geometry=False)
        self.addCleanup(win.close)
        win.go("settings")
        page = win.page("settings")
        self.assertIsNone(page.appearance)
        self.assertEqual(page.tab, "general")
        page.show_tab("appearance")
        self.assertIsNotNone(page.appearance)
        self.assertEqual(page.tab, "appearance")

    def test_the_controls_show_the_saved_settings(self):
        svc, _win, panel = self.make_window()
        self.assertTrue(panel.preset_buttons["miku"].isChecked())
        self.assertTrue(panel.accent_swatches["#34d9c8"].isChecked())
        self.assertFalse(panel.custom_chip.isChecked())
        self.assertTrue(panel.mode_buttons["dark"].isChecked())
        self.assertEqual((panel.opacity_row.value, panel.blur_row.value, panel.dim_row.value, panel.size_row.value), (58, 18, 25, 14))
        self.assertTrue(panel.font_buttons["inter"].isChecked())
        self.assertFalse(panel.remove_image_button.isEnabled())

    def test_clicking_a_preset_saves_it_and_the_window_follows(self):
        svc, win, panel = self.make_window()
        panel.preset_buttons["sakura"].click()
        self.assertEqual((svc.settings.theme, svc.settings.accent), ("light", "#ff78aa"))
        self.assertTrue(panel.preset_buttons["sakura"].isChecked())
        self.assertFalse(panel.preset_buttons["miku"].isChecked())
        self.assertTrue(pump(self.app, lambda: win.theme.current_mode == "light"))
        self.assertIn("#ff78aa", svc.settings.background_glows)

    def test_clicking_the_checked_preset_again_keeps_it_checked(self):
        _svc, _win, panel = self.make_window()
        panel.preset_buttons["miku"].click()
        self.assertTrue(panel.preset_buttons["miku"].isChecked())

    def test_presets_are_tool_buttons_with_the_bar_over_the_name(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QToolButton

        _svc, _win, panel = self.make_window()
        for key, b in panel.preset_buttons.items():
            self.assertIsInstance(b, QToolButton, key)
            self.assertEqual(b.toolButtonStyle(), Qt.ToolButtonStyle.ToolButtonTextUnderIcon, key)
            self.assertFalse(b.icon().isNull(), key)
            self.assertTrue(b.isCheckable(), key)
            self.assertIs(b.property("preset"), True, key)
            self.assertTrue(b.accessibleName().endswith("preset"), key)

    def test_the_two_panels_stack_when_the_window_is_too_narrow_for_them(self):
        _svc, win, panel = self.make_window()
        win.resize(1200, 760)
        self.assertTrue(pump(self.app, lambda: not panel.stacked))
        win.setMinimumSize(0, 0)
        win.resize(640, 600)
        self.assertTrue(pump(self.app, lambda: panel.stacked))
        win.resize(1200, 760)
        self.assertTrue(pump(self.app, lambda: not panel.stacked))

    def test_the_plain_buttons_are_secondary_actions(self):
        _svc, _win, panel = self.make_window()
        for b in (panel.choose_image_button, panel.remove_image_button, panel.reset_button):
            self.assertEqual(b.property("variant"), "secondary")

    def test_a_swatch_sets_the_accent_and_an_unknown_accent_lights_the_custom_chip(self):
        svc, _win, panel = self.make_window()
        panel.accent_swatches["#ff78aa"].click()
        self.assertEqual(svc.settings.accent, "#ff78aa")
        self.assertTrue(panel.accent_swatches["#ff78aa"].isChecked())
        self.assertFalse(panel.accent_swatches["#34d9c8"].isChecked())
        svc.update_settings(accent="#123456")
        pump(self.app, lambda: panel.custom_chip.isChecked())
        self.assertTrue(panel.custom_chip.isChecked())
        self.assertIn("#123456", panel.custom_chip.text())

    def test_mode_chips_write_the_theme_setting(self):
        svc, _win, panel = self.make_window()
        for key in ("light", "system", "auto", "dark"):
            panel.mode_buttons[key].click()
            self.assertEqual(svc.settings.theme, key)
        panel.mode_buttons["auto"].click()
        self.assertFalse(panel.auto_hint.isHidden())
        panel.mode_buttons["dark"].click()
        self.assertTrue(panel.auto_hint.isHidden())

    def test_a_slider_drag_is_sent_once_after_a_moment_of_quiet(self):
        svc, _win, panel = self.make_window()
        for v in range(30, 81, 10):
            panel.opacity_row.slider.setValue(v)
        self.assertEqual(svc.settings.panel_opacity, 0.0)
        self.assertTrue(panel._timer.isActive())
        self.assertTrue(pump(self.app, lambda: svc.settings.panel_opacity == 0.8))
        self.assertFalse(panel._timer.isActive())

    def test_blur_dim_size_and_font_are_saved(self):
        svc, _win, panel = self.make_window()
        panel.blur_row.slider.setValue(30)
        panel.dim_row.slider.setValue(40)
        panel.size_row.slider.setValue(16)
        panel.font_buttons["rounded"].click()
        pump(self.app, lambda: svc.settings.font_size == 16 and svc.settings.background_dim == 0.4)
        self.assertEqual((svc.settings.background_blur, svc.settings.background_dim, svc.settings.font_size, svc.settings.font),
                         (30, 0.4, 16, "rounded"))

    def test_showing_the_saved_state_sends_nothing(self):
        svc, _win, panel = self.make_window()
        panel.sync()
        self.assertFalse(panel._timer.isActive())
        self.assertEqual(panel._pending, {})

    def test_a_change_from_elsewhere_moves_the_controls(self):
        svc, _win, panel = self.make_window()
        svc.update_settings(accent="#8a7bff", background_blur=5, font="space_grotesk")
        self.assertTrue(pump(self.app, lambda: panel.accent_swatches["#8a7bff"].isChecked()))
        self.assertEqual(panel.blur_row.value, 5)
        self.assertTrue(panel.font_buttons["space_grotesk"].isChecked())

    def test_reset_goes_back_to_the_shipped_look(self):
        from app.gui.theme import appearance

        svc, _win, panel = self.make_window()
        svc.update_settings(**appearance.preset_changes("midnight"), panel_opacity=0.9, font="rounded", font_size=18)
        panel.reset_button.click()
        self.assertEqual(svc.settings.to_dict(), settings_mod.Settings(output_dir=svc.settings.output_dir).to_dict())
        self.assertTrue(panel.preset_buttons["miku"].isChecked())

    def test_a_picture_gives_accent_suggestions_and_removing_it_hides_them(self):
        from PIL import Image, ImageDraw

        svc, _win, panel = self.make_window()
        path = Path(self.home) / "cover.png"
        img = Image.new("RGB", (200, 200), (230, 40, 80))
        ImageDraw.Draw(img).rectangle([120, 0, 200, 200], fill=(40, 120, 230))
        img.save(path)
        svc.update_settings(background_image=str(path))
        self.assertTrue(pump(self.app, lambda: len(panel.suggest_swatches) == 2))
        self.assertFalse(panel.suggest_box.isHidden())
        self.assertTrue(panel.remove_image_button.isEnabled())
        panel.suggest_swatches[0].click()
        self.assertEqual(svc.settings.accent, panel.suggest_swatches[0].color_hex)
        panel.remove_image_button.click()
        self.assertEqual(svc.settings.background_image, "")
        self.assertTrue(pump(self.app, lambda: panel.suggest_swatches == []))
        self.assertTrue(panel.suggest_box.isHidden())

    def test_a_missing_font_is_said(self):
        svc, win, panel = self.make_window()
        with mock.patch.object(win.theme, "installed_families", return_value={"Arial"}):
            panel.font_buttons["rounded"].click()
            self.assertFalse(panel.font_note.isHidden())
            panel.font_buttons["inter"].click()
            self.assertFalse(panel.font_note.isHidden())
        with mock.patch.object(win.theme, "installed_families", return_value={"Inter"}):
            panel.sync()
            self.assertTrue(panel.font_note.isHidden())

    def test_a_refused_value_is_reported_not_raised(self):
        _svc, win, panel = self.make_window()
        panel.change_now(accent="not a colour")
        self.assertIn("not a colour", win.statusBar().currentMessage())

    def test_the_theme_switch_in_the_sidebar_and_the_screen_agree(self):
        svc, win, panel = self.make_window()
        win.theme_switch.buttons["light"].click()
        self.assertTrue(pump(self.app, lambda: panel.mode_buttons["light"].isChecked()))

    def test_the_picture_between_the_panels_is_not_hidden_by_the_scroll_area(self):
        _svc, _win, panel = self.make_window()
        body = panel.findChild(QWidgetType, "appearanceBody")
        self.assertFalse(body.autoFillBackground())


class MotionTest(QtCase):
    def make_window(self, animations="on"):
        from app.gui.window import MainWindow

        svc = self.make_service()
        svc.update_settings(animations=animations)
        win = MainWindow(svc, state_path=Path(self.home) / "ui_state.json", restore_geometry=False)
        self.addCleanup(win.close)
        win.show()
        self.app.processEvents()
        return svc, win

    def test_the_pill_sits_behind_the_checked_row(self):
        _svc, win = self.make_window("off")
        win.go("queue")
        self.assertEqual(win.nav_pill.geometry(), win.nav_rows["queue"].geometry())
        win.go("settings")
        self.assertEqual(win.nav_pill.geometry(), win.nav_rows["settings"].geometry())

    def test_the_pill_slides_when_motion_is_on_and_jumps_when_it_is_off(self):
        from app.gui import animate

        _svc, win = self.make_window("on")
        win.go("queue")
        self.assertTrue(animate.is_sliding(win.nav_pill))
        self.assertTrue(pump(self.app, lambda: not animate.is_sliding(win.nav_pill)))
        self.assertEqual(win.nav_pill.geometry(), win.nav_rows["queue"].geometry())
        svc = win.service
        svc.update_settings(animations="off")
        win.go("settings")
        self.assertFalse(animate.is_sliding(win.nav_pill))
        self.assertEqual(win.nav_pill.geometry(), win.nav_rows["settings"].geometry())

    def test_the_arriving_page_fades_in_and_leaves_no_effect_behind(self):
        from app.gui import animate

        _svc, win = self.make_window("on")
        win.go("queue")
        page = win.page("queue")
        self.assertTrue(animate.is_fading(page))
        self.assertTrue(pump(self.app, lambda: not animate.is_fading(page)))
        self.assertIsNone(page.graphicsEffect())

    def test_no_fade_when_animations_are_off_or_for_the_first_page(self):
        from app.gui import animate

        _svc, win = self.make_window("off")
        win.go("queue")
        self.assertFalse(animate.is_fading(win.page("queue")))
        _svc2, win2 = self.make_window("on")
        self.assertFalse(animate.is_fading(win2.page(win2.current_page)))

    def test_leaving_a_page_mid_fade_restores_it(self):
        from app.gui import animate

        _svc, win = self.make_window("on")
        win.go("queue")
        queue = win.page("queue")
        win.go("settings")
        self.assertFalse(animate.is_fading(queue))
        self.assertIsNone(queue.graphicsEffect())

    def test_the_motion_chips_write_the_setting(self):
        from app.gui.window import MainWindow

        svc = self.make_service()
        win = MainWindow(svc, state_path=Path(self.home) / "ui_state.json", restore_geometry=False)
        self.addCleanup(win.close)
        win.show()
        win.go("settings")
        win.page("settings").show_tab("appearance")
        panel = win.page("settings").appearance
        self.assertTrue(panel.motion_buttons["system"].isChecked())
        panel.motion_buttons["off"].click()
        self.assertEqual(svc.settings.animations, "off")
        self.assertTrue(panel.motion_buttons["off"].isChecked())


class HoverAndProgressTest(QtCase):
    def make_window(self, animations="on"):
        from app.gui.window import MainWindow

        svc = self.make_service()
        svc.update_settings(animations=animations)
        win = MainWindow(svc, state_path=Path(self.home) / "ui_state.json", restore_geometry=False)
        self.addCleanup(win.close)
        win.show()
        self.app.processEvents()
        return svc, win

    def fx(self, button):
        from app.gui import hover

        return getattr(button, hover._MARK)

    def test_plain_buttons_get_a_veil_but_the_accent_button_and_the_summary_do_not(self):
        _svc, win = self.make_window()
        win.go("search")
        self.assertIsNotNone(getattr(win.nav_buttons["queue"], "_utabako_hover_fx", None))
        self.assertIsNotNone(getattr(win.theme_switch.buttons["dark"], "_utabako_hover_fx", None))
        self.assertIsNone(getattr(win.page("search").add_button, "_utabako_hover_fx", None))
        self.assertIsNone(getattr(win.queue_summary, "_utabako_hover_fx", None))

    def test_each_button_is_set_up_only_once(self):
        from app.gui import hover

        _svc, win = self.make_window()
        self.assertEqual(hover.install_tree(win._sidebar, win.motion_enabled), 0)

    def test_hover_eases_in_and_out_when_motion_is_on(self):
        _svc, win = self.make_window("on")
        fx = self.fx(win.nav_buttons["library"])
        fx.set_hovered(True)
        self.assertTrue(fx.animating)
        self.assertTrue(pump(self.app, lambda: fx.level == 1.0))
        fx.set_pressed(True)
        self.assertTrue(pump(self.app, lambda: fx.level == 2.0))
        fx.set_hovered(False)
        self.assertTrue(pump(self.app, lambda: fx.level == 0.0))
        self.assertFalse(fx.animating)

    def test_hover_jumps_when_motion_is_off(self):
        _svc, win = self.make_window("off")
        fx = self.fx(win.nav_buttons["library"])
        fx.set_hovered(True)
        self.assertEqual(fx.level, 1.0)
        self.assertFalse(fx.animating)
        fx.set_hovered(False)
        self.assertEqual(fx.level, 0.0)

    def test_a_disabled_button_does_not_light_up(self):
        _svc, win = self.make_window("off")
        win.go("queue")
        button = win.page("queue").cancel_button
        button.setEnabled(False)
        fx = self.fx(button)
        fx.set_hovered(True)
        self.assertEqual(fx.level, 0.0)

    def test_progress_glides_forward_and_snaps_back(self):
        from app.gui.widgets import SmoothProgressBar

        bar = SmoothProgressBar(allowed=lambda: True)
        bar.show()
        bar.set_progress(60)
        self.assertTrue(bar.animating)
        self.assertTrue(pump(self.app, lambda: bar.value() == 600))
        bar.set_progress(10)
        self.assertFalse(bar.animating)
        self.assertEqual(bar.value(), 100)
        bar.set_progress(None)
        self.assertEqual(bar.value(), 0)

    def test_progress_jumps_without_motion_and_is_clamped(self):
        from app.gui.widgets import SmoothProgressBar

        bar = SmoothProgressBar(allowed=lambda: False)
        bar.show()
        bar.set_progress(55.5)
        self.assertEqual(bar.value(), 555)
        bar.set_progress(250)
        self.assertEqual(bar.target_percent, 100.0)
        bar.set_progress(-4)
        self.assertEqual(bar.value(), 0)

    def test_the_queue_preview_shows_a_progress_bar_only_for_unfinished_work(self):
        from app.gui.widgets import MediaCard

        card = MediaCard("Song", "Artist", "x")
        self.assertTrue(card.progress.isHidden())
        card.set_progress(40)
        self.assertFalse(card.progress.isHidden())
        card.set_progress(None)
        self.assertTrue(card.progress.isHidden())

    def test_an_idle_window_has_no_running_timer_or_animation(self):
        from PySide6.QtCore import QAbstractAnimation, QTimer

        _svc, win = self.make_window("on")
        for page in ("queue", "settings", "search"):
            win.go(page)
        win.page("settings").show_tab("appearance")
        fx = self.fx(win.nav_buttons["queue"])
        fx.set_hovered(True)
        fx.set_hovered(False)

        def quiet():
            timers = [t for t in win.findChildren(QTimer) if t.isActive()]
            running = [a for a in win.findChildren(QAbstractAnimation) if a.state() == QAbstractAnimation.State.Running]
            return not timers and not running

        self.assertTrue(pump(self.app, quiet, timeout=5.0))


class SettingsPageTest(QtCase):
    def make_page(self):
        from app.gui.window import MainWindow

        svc = self.make_service()
        win = MainWindow(svc, state_path=Path(self.home) / "ui_state.json", restore_geometry=False)
        self.addCleanup(win.close)
        win.show()
        win.go("settings")
        return win, win.page("settings")

    def test_the_general_tab_uses_the_shared_card_and_secondary_buttons(self):
        _win, page = self.make_page()
        self.assertEqual(page.open_data.property("variant"), "secondary")
        self.assertEqual(page.open_music.property("variant"), "secondary")

    def test_the_live_note_belongs_to_the_appearance_tab(self):
        _win, page = self.make_page()
        self.assertTrue(page.live_note.isHidden())
        page.show_tab("appearance")
        self.assertFalse(page.live_note.isHidden())
        page.show_tab("general")
        self.assertTrue(page.live_note.isHidden())

    def test_the_tab_buttons_have_accessible_names(self):
        _win, page = self.make_page()
        self.assertEqual(page.tab_buttons["general"].accessibleName(), "General settings")
        self.assertEqual(page.tab_buttons["appearance"].accessibleName(), "Appearance settings")


class FlowLayoutTest(QtCase):
    def test_a_full_row_continues_on_the_next_line(self):
        from PySide6.QtWidgets import QPushButton, QWidget

        from app.gui.widgets import FlowLayout

        host = QWidget()
        flow = FlowLayout(host, spacing=4)
        buttons = [QPushButton(f"button {i}") for i in range(6)]
        for b in buttons:
            flow.addWidget(b)
        one = buttons[0].sizeHint()
        two_per_line = one.width() * 2 + 4 + 2
        self.assertEqual(flow.heightForWidth(two_per_line), 3 * one.height() + 2 * 4)
        all_in_one = one.width() * 6 + 5 * 4 + 2
        self.assertEqual(flow.heightForWidth(all_in_one), one.height())
        self.assertGreater(flow.minimumSize().width(), 0)
        self.assertLess(flow.minimumSize().width(), all_in_one)


class RunGuiTest(QtCase):
    def test_smoke_run_opens_every_page(self):
        from app.gui import app as gui_app

        svc = self.make_service()
        with mock.patch.object(svc, "tool_report", return_value={"ffmpeg": ToolInfo("ffmpeg"), "js_runtime": ToolInfo("deno"), "yt_dlp": None}), \
                mock.patch("app.gui.uistate.state_path", return_value=Path(self.home) / "ui_state.json"), \
                mock.patch("builtins.print") as printed:
            code = gui_app.run_gui(smoke=True, service=svc)
        self.assertEqual(code, 0)
        self.assertIn("discover, library, queue, search, settings", printed.call_args[0][0])

    def test_missing_qt_gives_a_clear_message(self):
        from app.gui import app as gui_app

        with mock.patch.object(gui_app, "qt_available", return_value=False), mock.patch("builtins.print") as printed:
            self.assertEqual(gui_app.run_gui(), 1)
        self.assertIn("pip install PySide6-Essentials", printed.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
