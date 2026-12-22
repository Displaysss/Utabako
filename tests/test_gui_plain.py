import json
import tempfile
import unittest
from pathlib import Path

from app.core.service import JobRow
from app.gui import format as fmt
from app.gui import nav, uistate
from app.core.service import QueueStatus


class NavTest(unittest.TestCase):
    def test_order_matches_the_design(self):
        self.assertEqual(nav.page_ids(), ["search", "discover", "queue", "library", "settings"])

    def test_shortcuts_are_unique_ctrl_digits(self):
        keys = [p.shortcut for p in nav.PAGES]
        self.assertEqual(len(set(keys)), len(keys))
        self.assertEqual(keys, [f"Ctrl+{i}" for i in range(1, 6)])

    def test_unknown_page_falls_back(self):
        self.assertEqual(nav.valid_page("nope"), nav.DEFAULT_PAGE)
        self.assertEqual(nav.valid_page(None), nav.DEFAULT_PAGE)
        self.assertEqual(nav.valid_page("library"), "library")
        with self.assertRaises(KeyError):
            nav.page_def("nope")

    def test_neighbour_wraps(self):
        self.assertEqual(nav.neighbour("settings", 1), "search")
        self.assertEqual(nav.neighbour("search", -1), "settings")
        self.assertEqual(nav.neighbour("queue", 1), "library")


class UiStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "ui_state.json"

    def test_round_trip(self):
        self.assertTrue(uistate.save(uistate.UiState(page="queue", geometry="QUJD", maximized=True), self.path))
        got = uistate.load(self.path)
        self.assertEqual((got.page, got.geometry, got.maximized), ("queue", "QUJD", True))

    def test_missing_file_gives_defaults(self):
        self.assertEqual(uistate.load(self.path), uistate.UiState())

    def test_damaged_file_gives_defaults(self):
        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(uistate.load(self.path), uistate.UiState())
        self.path.write_text("[1, 2]", encoding="utf-8")
        self.assertEqual(uistate.load(self.path), uistate.UiState())

    def test_bad_values_are_replaced_one_by_one(self):
        self.path.write_text(json.dumps({"page": "gone", "geometry": 5, "maximized": 1}), encoding="utf-8")
        got = uistate.load(self.path)
        self.assertEqual((got.page, got.geometry, got.maximized), (nav.DEFAULT_PAGE, "", True))

    def test_unwritable_place_does_not_raise(self):
        self.assertFalse(uistate.save(uistate.UiState(), Path(self.tmp.name) / "no_such_folder" / "x.json"))


def row(state, **kw):
    return JobRow(1, "input", "Title", "Artist", state, **kw)


class FormatTest(unittest.TestCase):
    def test_state_labels(self):
        self.assertEqual(fmt.state_label("queued"), "Waiting")
        self.assertEqual(fmt.state_label("queued", waiting_retry=True), "Retrying soon")
        self.assertEqual(fmt.state_label("syncing"), "Syncing")
        self.assertEqual(fmt.state_label("from_the_future"), "From_the_future")

    def test_speed_and_eta(self):
        self.assertEqual(fmt.format_speed(None), "")
        self.assertEqual(fmt.format_speed(500), "500 B/s")
        self.assertEqual(fmt.format_speed(1536), "1.5 KB/s")
        self.assertEqual(fmt.format_speed(3 * 1024 * 1024), "3.0 MB/s")
        self.assertEqual(fmt.format_eta(None), "")
        self.assertEqual(fmt.format_eta(75), "1:15")
        self.assertEqual(fmt.format_eta(3725), "1:02:05")

    def test_progress_text_while_running(self):
        self.assertEqual(fmt.progress_text(row("downloading", percent=72.4, speed=2 * 1024 * 1024, eta=12)), "72%  ·  2.0 MB/s  ·  ETA 0:12")
        self.assertEqual(fmt.progress_text(row("syncing", percent=None, message="stable-ts base")), "stable-ts base")
        self.assertEqual(fmt.progress_text(row("lyrics", stage="lyrics")), "lyrics")

    def test_bar_percent(self):
        self.assertEqual(fmt.bar_percent(row("downloading", percent=40.0)), 40.0)
        self.assertEqual(fmt.bar_percent(row("downloading", percent=None)), 0.0)
        self.assertEqual(fmt.bar_percent(row("downloading", stage="converting")), 100.0)
        self.assertEqual(fmt.bar_percent(row("syncing", percent=30.0)), 30.0)
        self.assertEqual(fmt.bar_percent(row("tagging")), 100.0)
        for state in ("queued", "done", "failed", "cancelled"):
            self.assertIsNone(fmt.bar_percent(row(state)))

    def test_progress_text_when_finished(self):
        self.assertEqual(fmt.progress_text(row("done")), "")
        self.assertEqual(fmt.progress_text(row("done", needs_review=True)), "needs review")
        self.assertEqual(fmt.progress_text(row("done", warnings=("a", "b"))), "2 warning(s)")
        self.assertEqual(fmt.progress_text(row("failed", error="no network")), "no network")
        self.assertEqual(fmt.progress_text(row("cancelled")), "")

    def test_retry_wait_shows_why(self):
        self.assertEqual(fmt.progress_text(row("queued", waiting_retry=True, message="try 1 of 3 failed; trying again in 30 s")),
                         "try 1 of 3 failed; trying again in 30 s")
        self.assertEqual(fmt.progress_text(row("queued")), "")

    def test_status_line(self):
        self.assertEqual(fmt.status_line(QueueStatus({})), "Queue idle")
        self.assertEqual(fmt.status_line(QueueStatus({"queued": 2, "failed": 1})), "2 waiting  ·  1 failed")
        self.assertIn("another Utabako", fmt.status_line(QueueStatus({}, owner=False)))


if __name__ == "__main__":
    unittest.main()


class ArchitectureTest(unittest.TestCase):

    ROOT = Path(__file__).resolve().parents[1] / "app"

    @classmethod
    def setUpClass(cls):
        import ast

        cls.imports: dict[Path, set[str]] = {}
        for path in cls.ROOT.rglob("*.py"):
            names: set[str] = set()
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    names.update(a.name for a in node.names)
                elif isinstance(node, ast.ImportFrom):
                    names.add(node.module or "")
            cls.imports[path] = names

    def test_core_never_imports_the_gui_or_qt(self):
        for path, names in self.imports.items():
            if "core" in path.relative_to(self.ROOT).parts:
                bad = [n for n in names if n.startswith(("app.gui", "PySide6"))]
                self.assertEqual(bad, [], f"{path.name} imports {bad}")

    def test_only_the_gui_package_imports_qt(self):
        for path, names in self.imports.items():
            if any(n.startswith("PySide6") for n in names):
                self.assertIn("gui", path.relative_to(self.ROOT).parts, f"{path} imports Qt outside app/gui")

    def test_plain_gui_modules_import_no_qt(self):
        for name in ("nav", "format", "uistate", "__init__"):
            names = self.imports[self.ROOT / "gui" / f"{name}.py"]
            self.assertEqual([n for n in names if n.startswith("PySide6")], [], name)

    def test_the_theme_engine_has_no_qt_except_its_manager_and_backdrop(self):
        theme = self.ROOT / "gui" / "theme"
        plain = [p for p in theme.glob("*.py") if p.name not in ("manager.py", "backdrop.py")]
        self.assertGreaterEqual(len(plain), 6)
        for path in plain:
            self.assertEqual([n for n in self.imports[path] if n.startswith("PySide6")], [], path.name)

    def test_the_cli_reaches_qt_only_through_the_launcher(self):
        names = self.imports[self.ROOT / "cli" / "main.py"]
        self.assertEqual([n for n in names if n.startswith("PySide6")], [])

    def test_gui_command_is_wired(self):
        from app.cli.main import build_parser

        args = build_parser().parse_args(["gui", "--smoke", "--page", "queue", "--no-queue"])
        self.assertTrue(args.smoke and args.no_queue)
        self.assertEqual(args.page, "queue")
