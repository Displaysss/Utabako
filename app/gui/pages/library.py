from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QLineEdit, QComboBox,
                               QPushButton, QListWidget, QListWidgetItem, QVBoxLayout)

from app.core import bulk, library
from app.core.tagger.files import handler_for
from app.gui.widgets import round_popup
from app.gui.bulkedit import BulkEditDialog
from app.gui.context import AppContext
from app.gui.pages.base import Page, line_input, muted, page_header, primary, secondary


class LibraryPage(Page):
    page_id = "library"

    def __init__(self, ctx: AppContext, parent=None) -> None:
        super().__init__(ctx, parent)
        self.setObjectName("page_library")
        self._busy = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.addWidget(page_header("Library", "Your finished songs and their lyrics. Double-click to play."))
        bar = QHBoxLayout()
        self.search = line_input(QLineEdit(), accessible_name="Filter the library")
        self.search.setPlaceholderText("Filter by title, artist or album")
        self.state = round_popup(QComboBox())
        self.state.setAccessibleName("Lyrics filter")
        for key, label in library.FILTERS:
            self.state.addItem(label, key)
        self.rescan_button = secondary(QPushButton("Rescan"))
        self.fetch_button = primary(QPushButton("Re-fetch lyrics"))
        self.edit_button = secondary(QPushButton("Edit tags..."))
        self.rescan_button.setProperty("variant", "secondary")
        for widget in (self.search, self.state, self.rescan_button, self.edit_button, self.fetch_button):
            bar.addWidget(widget, 1 if widget is self.search else 0)
        lay.addLayout(bar)
        self.table = QListWidget()
        self.table.setObjectName("libraryList")
        self.table.setAccessibleName("Songs")
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setIconSize(QSize(56, 56))
        self.table.setSpacing(4)
        self.table.viewport().setAutoFillBackground(False)
        self._covers: dict[str, QIcon] = {}
        self._placeholder = QIcon(str(Path(__file__).parent.parent / "assets" / "utabako-icon-256.png"))
        lay.addWidget(self.table, 1)
        self.status = muted(QLabel(""))
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.search.textChanged.connect(lambda _t: self.refresh())
        self.state.currentIndexChanged.connect(lambda _i: self.refresh())
        self.table.itemSelectionChanged.connect(self._buttons)
        self.table.itemDoubleClicked.connect(self.play_item)
        self.rescan_button.clicked.connect(self.rescan)
        self.fetch_button.clicked.connect(self.refetch)
        self.edit_button.clicked.connect(self.edit_tags)
        self._buttons()

    def on_show(self) -> None:
        self.refresh()
        self.rescan()

    def selected_paths(self) -> list[str]:
        return list(dict.fromkeys(i.data(Qt.ItemDataRole.UserRole) for i in self.table.selectedItems()))

    def selected_path(self) -> str | None:
        paths = self.selected_paths()
        return paths[0] if len(paths) == 1 else None

    def play_item(self, clicked: QListWidgetItem) -> None:
        paths = [self.table.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.table.count())]
        self.ctx.play(paths, self.table.row(clicked))

    def _buttons(self) -> None:
        self.rescan_button.setEnabled(not self._busy)
        self.fetch_button.setEnabled(not self._busy and self.selected_path() is not None)
        self.edit_button.setEnabled(not self._busy and bool(self.selected_paths()))

    def refresh(self) -> None:
        keep = set(self.selected_paths())
        found = library.rows(self.ctx.service.cache, self.search.text(), self.state.currentData())
        self.table.blockSignals(True)
        self.table.clear()
        for row in found:
            badge = "Needs review" if row["review"] else library.BADGES.get(row["lyrics_state"], "?")
            names = " · ".join(x for x in (row["artist"], row["album"]) if x)
            item = QListWidgetItem(self._covers.get(row["path"], self._placeholder), f"{row['title']}\n{names}\n{badge}")
            item.setData(Qt.ItemDataRole.UserRole, row["path"])
            item.setToolTip(row["path"])
            self.table.addItem(item)
            if row["path"] in keep:
                item.setSelected(True)
        self.table.blockSignals(False)
        self._buttons()
        self._load_covers([r["path"] for r in found if r["path"] not in self._covers])

    def _load_covers(self, wanted: list[str]) -> None:
        if not wanted:
            return

        def work() -> dict:
            images = {}
            for path in wanted:
                try:
                    cover = handler_for(path).read(path).cover
                    if cover:
                        images[path] = QImage.fromData(cover.data).scaled(
                            112, 112, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                except Exception:
                    pass
            return images

        def done(images: dict) -> None:
            for path in wanted:
                image = images.get(path)
                self._covers[path] = self._placeholder if image is None or image.isNull() else QIcon(QPixmap.fromImage(image))
            for i in range(self.table.count()):
                item = self.table.item(i)
                item.setIcon(self._covers.get(item.data(Qt.ItemDataRole.UserRole), self._placeholder))

        self.ctx.tasks.submit(work, done)

    def _run(self, message: str, work, done) -> None:
        if self._busy:
            return
        self._busy = True
        self.status.setText(message)
        self._buttons()

        def finish(text: str) -> None:
            self._busy = False
            self.refresh()
            self.status.setText(text)

        self._covers.clear()
        self.ctx.tasks.submit(work, lambda value: finish(done(value)), lambda exc: finish(f"Failed: {exc}"))

    def rescan(self) -> None:
        cache, folder = self.ctx.service.cache, self.ctx.service.output_dir()

        def done(r: dict) -> str:
            if r["missing_folder"]:
                return f"Output folder not found: {folder}"
            text = f"{len(library.rows(cache))} song(s) in {folder}"
            return text + (f" ({r['failed']} files could not be read)" if r["failed"] else "")

        self._run("Scanning...", lambda: library.rescan(cache, folder), done)

    def refetch(self) -> None:
        path = self.selected_path()
        if not path:
            return
        service = self.ctx.service
        cache, folder = service.cache, service.output_dir()

        self.ctx.release_player()

        def work() -> str:
            from app.core.pipeline import build_services

            svc = build_services(service.settings, cache=cache, own_http=True)
            try:
                return library.refetch(svc, cache, path, folder)
            finally:
                svc.close()

        self._run("Looking for lyrics...", work, str)

    def edit_tags(self) -> None:
        paths = self.selected_paths()
        if not paths or self._busy:
            return
        items, errors = bulk.load(paths)
        if errors:
            self.status.setText("Could not read: " + "; ".join(errors[:3]))
            return
        dialog = BulkEditDialog(items, self)
        if not dialog.exec():
            return
        changes, service = dialog.changes(), self.ctx.service
        cache, folder = service.cache, service.output_dir()
        self.ctx.release_player()
        self._run("Writing tags...", lambda: bulk.apply(cache, items, changes, folder), str)
