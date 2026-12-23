from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from app.gui.pages.base import secondary
from app.gui.tasks import TaskRunner
from app.gui.widgets import MediaCard

PAGE_SIZE = 80
TWO_COLUMNS_FROM = 720


class SongGrid(QWidget):

    def __init__(self, make_card: Callable[[object, TaskRunner], MediaCard], thumbs: TaskRunner, *, title: str = "",
                 is_owned: Callable[[object], bool] = lambda _row: False, footer: bool = False,
                 action: tuple[str, Callable[["SongGrid"], None]] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.make_card, self.thumbs, self.is_owned = make_card, thumbs, is_owned
        self.rows: list = []
        self.cards: list[MediaCard] = []
        self.hide_owned = True
        self.limit = PAGE_SIZE
        self.columns = 2

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)
        head = QHBoxLayout()
        self.title = QLabel(title)
        self.title.setObjectName("mediaTitle")
        head.addWidget(self.title, 1)
        if action:
            label, run = action
            button = secondary(QPushButton(label))
            button.clicked.connect(lambda _c=False: run(self))
            head.addWidget(button)
        self.more_button = secondary(QPushButton("Load more results" if footer else "Show more"))
        self.more_button.clicked.connect(self.show_more)
        self.grid = QGridLayout()
        self.grid.setSpacing(8)
        if footer:
            outer.addLayout(head)
            outer.addLayout(self.grid)
            outer.addWidget(self.more_button, 0, Qt.AlignmentFlag.AlignHCenter)
        else:
            head.addWidget(self.more_button)
            outer.addLayout(head)
            outer.addLayout(self.grid)
        self.hide()

    def visible_rows(self) -> list:
        return [r for r in self.rows if not (self.hide_owned and self.is_owned(r))]

    def set_rows(self, rows: list) -> None:
        self.rows, self.limit = list(rows), PAGE_SIZE
        self.rebuild()

    def set_hide_owned(self, hide: bool) -> None:
        self.hide_owned = hide
        self.rebuild()

    def show_more(self) -> None:
        self.limit += PAGE_SIZE
        self._fill()

    def rebuild(self) -> None:
        for card in self.cards:
            self.grid.removeWidget(card)
            card.hide()
            card.deleteLater()
        self.cards = []
        self._fill()

    def _fill(self) -> None:
        rows = self.visible_rows()
        for row in rows[len(self.cards):self.limit]:
            card = self.make_card(row, self.thumbs)
            self.cards.append(card)
            self._place(card, len(self.cards) - 1)
        self.more_button.setVisible(len(rows) > len(self.cards))
        self.setVisible(bool(rows))

    def _place(self, card: MediaCard, index: int) -> None:
        self.grid.addWidget(card, index // self.columns, index % self.columns)
        for column in (0, 1):
            self.grid.setColumnStretch(column, 1 if column < self.columns else 0)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        columns = 2 if self.width() >= TWO_COLUMNS_FROM else 1
        if columns != self.columns:
            self.columns = columns
            for index, card in enumerate(self.cards):
                self.grid.removeWidget(card)
                self._place(card, index)
