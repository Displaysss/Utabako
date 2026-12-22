from __future__ import annotations

import dataclasses
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QPushButton, QStyledItemDelegate, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from app.core.tagger.files import handler_for
from app.gui import thumbs
from app.core.models import JobState
from app.core.service import JobRow
from app.gui import format as fmt
from app.gui.context import AppContext
from app.gui.pages.base import Page, muted, page_header, secondary, surface
from app.gui.widgets import MediaCard, SmoothProgressBar

COLUMNS = ("#", "Song", "State", "Progress")
COL_ID, COL_SONG, COL_STATE, COL_PROGRESS = range(4)
BAR_ROLE = Qt.ItemDataRole.UserRole + 1


class _ProgressDelegate(QStyledItemDelegate):

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        if index.data(BAR_ROLE):
            option.text = ""


class _ProgressCell(QWidget):
    def __init__(self, motion_allowed) -> None:
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 10, 8)
        lay.setSpacing(4)
        self.label = QLabel()
        self.label.setMinimumWidth(0)
        self.bar = SmoothProgressBar(accessible_name="Download progress", allowed=motion_allowed)
        lay.addWidget(self.label)
        lay.addWidget(self.bar)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)


class QueuePage(Page):
    page_id = "queue"

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(ctx, parent)
        self.setObjectName("page_queue")
        self._items: dict[int, QTableWidgetItem] = {}
        self._rows: dict[int, JobRow] = {}
        self._dirty = True
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(10)
        lay.addWidget(page_header("Queue"))

        bar = QHBoxLayout()
        self.pause_button = secondary(QPushButton("Pause"))
        self.cancel_button = secondary(QPushButton("Cancel"))
        self.retry_button = secondary(QPushButton("Retry"))
        self.remove_button = secondary(QPushButton("Remove"))
        self.clear_button = secondary(QPushButton("Clear finished"))
        for b in (self.pause_button, self.cancel_button, self.retry_button, self.remove_button):
            bar.addWidget(b)
        bar.addStretch(1)
        bar.addWidget(self.clear_button)
        lay.addLayout(bar)

        self.media_preview = MediaCard(artwork_size=48, motion_allowed=ctx.motion_enabled)
        self.media_preview.setObjectName("queueMediaPreview")
        self.media_preview.hide()
        lay.addWidget(self.media_preview)

        self.table_panel = surface(QFrame())
        self.table_panel.setObjectName("glassCard")
        table_layout = QVBoxLayout(self.table_panel)
        table_layout.setContentsMargins(8, 8, 8, 8)
        table_layout.setSpacing(0)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setAccessibleName("Download queue")
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setIconSize(QSize(40, 40))
        self.table.verticalHeader().setDefaultSectionSize(52)
        self._covers: dict[str, QIcon] = {}
        self._placeholder = QIcon(str(Path(__file__).parents[1] / "assets" / "utabako.ico"))
        self.table.setTabKeyNavigation(False)
        self.table.setItemDelegateForColumn(COL_PROGRESS, _ProgressDelegate(self.table))
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(COL_ID, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(COL_SONG, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(COL_STATE, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(COL_PROGRESS, QHeaderView.ResizeMode.Stretch)
        table_layout.addWidget(self.table)
        lay.addWidget(self.table_panel, 1)
        self.empty_label = muted(QLabel("The queue is empty. Add a song on the Search page."))
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.empty_label)

        self.pause_button.clicked.connect(self._toggle_pause)
        self.cancel_button.clicked.connect(self._cancel_selected)
        self.retry_button.clicked.connect(self._retry_selected)
        self.remove_button.clicked.connect(self._remove_selected)
        self.clear_button.clicked.connect(self._clear_finished)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        ctx.bridge.job_state_changed.connect(self._state_changed)
        ctx.bridge.job_progress.connect(self._progress)
        self.reload()

    def on_show(self) -> None:
        if self._dirty:
            self.reload()
        self._update_buttons()

    def reload(self) -> None:
        rows = self.ctx.service.jobs()
        selected = set(self.selected_ids())
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(0)
            self._items.clear()
            self._rows.clear()
            for row in rows:
                self._add_row(row)
            for jid in selected:
                item = self._items.get(jid)
                if item is not None:
                    self.table.selectRow(item.row())
        finally:
            self.table.setUpdatesEnabled(True)
        self._dirty = False
        self._after_change()

    def _add_row(self, row: JobRow) -> None:
        r = self.table.rowCount()
        self.table.insertRow(r)
        id_item = QTableWidgetItem(str(row.id))
        id_item.setData(Qt.ItemDataRole.UserRole, row.id)
        self.table.setItem(r, COL_ID, id_item)
        for col in (COL_SONG, COL_STATE, COL_PROGRESS):
            self.table.setItem(r, col, QTableWidgetItem())
        self._items[row.id] = id_item
        self._set_row(row)

    def _set_row(self, row: JobRow) -> None:
        item = self._items[row.id]
        r = item.row()
        self._rows[row.id] = row
        song = row.display_title + (f"  —  {row.artist}" if row.artist and row.title else "")
        self.table.item(r, COL_SONG).setText(song)
        self.table.item(r, COL_SONG).setToolTip(row.input)
        self._show_cover(row)
        state = fmt.state_label(row.state, row.waiting_retry)
        self.table.item(r, COL_STATE).setText(state)
        progress = fmt.progress_text(row)
        self.table.item(r, COL_PROGRESS).setText(progress)
        self.table.item(r, COL_PROGRESS).setToolTip("\n".join(row.warnings) if row.warnings else progress)
        self._set_bar(r, row, progress)

    def _set_bar(self, r: int, row: JobRow, text: str) -> None:
        percent = fmt.bar_percent(row)
        cell = self.table.cellWidget(r, COL_PROGRESS)
        self.table.item(r, COL_PROGRESS).setData(BAR_ROLE, percent is not None)
        if percent is None:
            if cell is not None:
                self.table.removeCellWidget(r, COL_PROGRESS)
            return
        if cell is None:
            cell = _ProgressCell(self.ctx.motion_enabled)
            self.table.setCellWidget(r, COL_PROGRESS, cell)
        cell.label.setText(text)
        cell.bar.set_progress(percent)

    def _show_cover(self, row: JobRow) -> None:
        key = row.path or thumbs.video_id(row.input) or ""
        item = self.table.item(self._items[row.id].row(), COL_SONG)
        item.setIcon(self._covers.get(key, self._placeholder))
        if not key or key in self._covers:
            return
        self._covers[key] = self._placeholder

        def work() -> QImage:
            if row.path:
                cover = handler_for(row.path).read(row.path).cover
                return QImage.fromData(cover.data) if cover else QImage()
            return thumbs.fetch(key)

        def done(image: QImage, key=key) -> None:
            if image.isNull():
                return
            self._covers[key] = QIcon(QPixmap.fromImage(image.scaled(
                80, 80, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)))
            for r in self._rows.values():
                if (r.path or thumbs.video_id(r.input) or "") == key and r.id in self._items:
                    self.table.item(self._items[r.id].row(), COL_SONG).setIcon(self._covers[key])

        self.ctx.tasks.submit(work, done, lambda _exc: None)

    def _state_changed(self, event) -> None:
        if not self.isVisible():
            self._dirty = True
            return
        row = self.ctx.service.job(event.job_id)
        if row is None:
            self._dirty = True
            self.reload()
            return
        if row.id in self._items:
            self._set_row(row)
        else:
            self._add_row(row)
        self._after_change()

    def _progress(self, event) -> None:
        if not self.isVisible():
            self._dirty = True
            return
        old = self._rows.get(event.job_id)
        if old is None or event.job_id not in self._items:
            return
        live = self.ctx.service.progress_of(event.job_id) or {}
        percent = live.get("percent")
        self._set_row(dataclasses.replace(
            old, stage=event.stage, percent=None if percent is None else float(percent), message=event.message,
            speed=live.get("speed"), eta=live.get("eta")))
        self._update_buttons()

    def _after_change(self) -> None:
        self.empty_label.setVisible(self.table.rowCount() == 0)
        self._update_buttons()

    def selected_ids(self) -> list[int]:
        ids = []
        for index in self.table.selectionModel().selectedRows():
            jid = self.table.item(index.row(), COL_ID).data(Qt.ItemDataRole.UserRole)
            ids.append(int(jid))
        return ids

    def _selected_rows(self) -> list[JobRow]:
        return [self._rows[i] for i in self.selected_ids() if i in self._rows]

    def _update_buttons(self) -> None:
        rows = self._selected_rows()
        self.cancel_button.setEnabled(any(not r.finished for r in rows))
        self.retry_button.setEnabled(any(r.state in (JobState.FAILED.value, JobState.CANCELLED.value) for r in rows))
        self.remove_button.setEnabled(any(r.finished for r in rows))
        self.clear_button.setEnabled(any(r.finished for r in self._rows.values()))
        self.pause_button.setText("Resume" if self.ctx.service.paused else "Pause")
        self._update_media_preview(rows)

    def _update_media_preview(self, rows: list[JobRow]) -> None:
        if len(rows) != 1:
            self.media_preview.hide()
            return
        row = rows[0]
        title = row.display_title or row.input
        detail = f"{fmt.state_label(row.state, row.waiting_retry)} · {fmt.progress_text(row)}"
        if row.warnings:
            detail = f"{detail} · {row.warnings[0]}"
        self.media_preview.set_metadata(title, row.artist or "", detail)
        self.media_preview.set_progress(row.percent if not row.finished else None)
        self.media_preview.setToolTip(row.input)
        self.media_preview.show()

    def _toggle_pause(self) -> None:
        svc = self.ctx.service
        svc.resume() if svc.paused else svc.pause()
        self.ctx.notify("Queue paused: running songs finish, no new one starts" if svc.paused else "Queue resumed")
        self._update_buttons()
        self.ctx.bridge.queue_changed.emit()

    def _cancel_selected(self) -> None:
        for r in self._selected_rows():
            if not r.finished:
                self.ctx.service.cancel(r.id)
        self._refresh_after_action()

    def _retry_selected(self) -> None:
        for r in self._selected_rows():
            if r.state in (JobState.FAILED.value, JobState.CANCELLED.value):
                self.ctx.service.retry(r.id)
        self._refresh_after_action()

    def _remove_selected(self) -> None:
        for r in self._selected_rows():
            if r.finished:
                self.ctx.service.remove(r.id)
        self.reload()
        self.ctx.bridge.queue_changed.emit()

    def _clear_finished(self) -> None:
        n = self.ctx.service.clear_finished()
        self.ctx.notify(f"Removed {n} finished song(s) from the list")
        self.reload()
        self.ctx.bridge.queue_changed.emit()

    def _refresh_after_action(self) -> None:
        self.reload()
        self.ctx.bridge.queue_changed.emit()
