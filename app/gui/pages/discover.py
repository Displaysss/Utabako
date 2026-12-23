from __future__ import annotations

from PySide6.QtWidgets import QButtonGroup, QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget

from app.gui.widgets import round_popup
from app.gui import discoverlogic, owned, thumbs, vocalogic
from app.gui.songgrid import SongGrid
from app.gui.tasks import TaskRunner
from app.gui.context import AppContext
from app.gui.pages.base import Page, line_input, muted, page_header, secondary
from app.gui.widgets import MediaCard


class DiscoverPage(Page):
    page_id = "discover"

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(ctx, parent)
        self.setObjectName("page_discover")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(12)
        lay.addWidget(page_header("Discover", "Songs like yours, charts and moods."))
        tabs = QHBoxLayout()
        self.tabs = QButtonGroup(self)
        for key, label in (("foryou", "For you"), ("charts", "Charts"), ("moods", "Moods"), ("vocadb", "VocaDB")):
            b = QPushButton(label)
            b.setProperty("chip", True)
            b.setCheckable(True)
            b.setChecked(key == "foryou")
            b.clicked.connect(lambda _c=False, k=key: self.show_tab(k))
            self.tabs.addButton(b)
            tabs.addWidget(b)
        tabs.addStretch(1)
        self.hide_owned = QCheckBox("Hide songs in my library")
        self.hide_owned.setChecked(True)
        self.hide_owned.toggled.connect(lambda on: [grid.set_hide_owned(on) for grid in self.grids])
        tabs.addWidget(self.hide_owned)
        self.country = round_popup(QComboBox())
        self.country.setAccessibleName("Chart country")
        for code, name in discoverlogic.COUNTRIES:
            self.country.addItem(name, code)
        self.country.hide()
        self.country.activated.connect(lambda _i: self.show_tab("charts"))
        self.back = secondary(QPushButton("Back"))
        self.back.hide()
        self.back.clicked.connect(self._go_back)
        tabs.addWidget(self.country)
        tabs.addWidget(self.back)
        lay.addLayout(tabs)
        self._tab = "foryou"
        self._path: list[tuple[str, str]] = []
        self._number = 0
        self.artist = line_input(QLineEdit(), accessible_name="Producer or vocalist")
        self.artist.setPlaceholderText("Find a producer or vocalist, then press Enter")
        self.artist.returnPressed.connect(self._find_artist)
        self.artist.hide()
        lay.addWidget(self.artist)
        row = QHBoxLayout()
        self.status = muted(QLabel(""))
        self.status.setWordWrap(True)
        self.refresh = secondary(QPushButton("Refresh"))
        row.addWidget(self.status, 1)
        row.addWidget(self.refresh)
        lay.addLayout(row)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        body = QWidget()
        self.list = QVBoxLayout(body)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(8)
        self.list.addStretch(1)
        scroll.setWidget(body)
        body.setAutoFillBackground(False)
        scroll.viewport().setAutoFillBackground(False)
        lay.addWidget(scroll, 1)
        self.grids: list[SongGrid] = []
        self.owned = owned.Owned()
        self.thumbs = TaskRunner(self, max_threads=6)
        self._loaded = False
        self.refresh.clicked.connect(self.load)

    def on_show(self) -> None:
        if not self._loaded:
            self.load()

    def show_tab(self, tab: str) -> None:
        self._tab = tab
        self._path = [("charts", self.country.currentData())] if tab == "charts" else [("moods", "")] if tab == "moods" else [("home", "")] if tab == "vocadb" else []
        self.load()

    def _find_artist(self) -> None:
        name = self.artist.text().strip()
        if name:
            self._path = [("home", ""), ("find", name)]
            self.load()

    def _open(self, kind: str, value: str) -> None:
        self._path.append((kind, value))
        self.load()

    def _go_back(self) -> None:
        self._path.pop()
        self.load()

    def load(self) -> None:
        self._number += 1
        number = self._number
        self.country.setVisible(self._tab == "charts")
        self.back.setVisible(len(self._path) > 1)
        self._fill([])
        self.owned = owned.load(self.ctx.service)
        self.artist.setVisible(self._tab == "vocadb")
        if self._tab == "foryou":
            history = owned.history(self.ctx.service)
            if not history:
                self.status.setText("Download a few songs first. Recommendations are based on them.")
                return

            def work():
                return discoverlogic.shelves(history)
        elif self._tab == "vocadb":
            kind, value = self._path[-1]
            settings = self.ctx.service.settings

            def work():
                return vocalogic.run(kind, value, settings)
        else:
            kind, value = self._path[-1]

            def work():
                return discoverlogic.browse(kind, value)
        self.status.setText("Loading ...")
        self.ctx.tasks.submit(work, lambda rows: self._show(number, rows), lambda exc: self._failed(number, exc))

    def _failed(self, number: int, exc: BaseException) -> None:
        if number == self._number:
            self.status.setText(f"This could not be loaded: {exc}")

    def _show(self, number: int, rows: list) -> None:
        if number != self._number:
            return
        self._loaded = True
        self.status.setText("" if rows else "Nothing found here.")
        self._fill(rows)

    @property
    def cards(self) -> list[MediaCard]:
        return [card for grid in self.grids for card in grid.cards]

    def _fill(self, rows: list) -> None:
        for grid in self.grids:
            grid.hide()
            grid.deleteLater()
        self.grids = []
        if not rows:
            return
        sections = rows if isinstance(rows[0], tuple) else [("", rows)]
        for title, entries in sections:
            grid = SongGrid(self._card, self.thumbs, title=title, is_owned=self._owned_path)
            grid.hide_owned = self.hide_owned.isChecked()
            self.list.insertWidget(self.list.count() - 1, grid)
            grid.set_rows(entries)
            self.grids.append(grid)

    def _owned_path(self, r: dict) -> str | None:
        if r["kind"] not in ("song", "input"):
            return None
        return self.owned.find(r["value"], r["title"], r["detail"])

    def _card(self, r: dict, runner) -> MediaCard:
        card = MediaCard(r["title"], r["detail"], artwork_size=48, motion_allowed=self.ctx.motion_enabled)
        song = r["kind"] in ("song", "input")
        path = self._owned_path(r)
        if path:
            card.layout().addWidget(muted(QLabel("In library")))
        button = secondary(QPushButton("Play" if path else "Add to queue" if song else "Open"))
        button.setAccessibleName(f"{button.text()}: {r['title']}")
        if path:
            button.clicked.connect(lambda _c=False, p=path: self.ctx.play([p]))
        elif song:
            link = r["value"] if r["kind"] == "input" else f"https://music.youtube.com/watch?v={r['value']}"
            button.clicked.connect(lambda _c=False, v=link, b=button: self._add(v, b))
        else:
            button.clicked.connect(lambda _c=False, k=r["kind"], v=r["value"]: self._open(k, v))
        card.layout().addWidget(button)
        if song:
            thumbs.load_into(card, r["value"], runner)
        return card

    def _add(self, text: str, button: QPushButton) -> None:
        result = self.ctx.service.add_inputs([text])[0]
        button.setText("Added" if result.ok else "Not added")
        button.setEnabled(False)
