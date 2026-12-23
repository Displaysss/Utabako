from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QCheckBox, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget

from app.core.meta import playlist
from app.gui import owned, previewlogic, searchlogic
from app.gui.songgrid import SongGrid
from app.gui.tasks import TaskRunner
from app.gui.tageditor import TagEditor

from app.gui.context import AppContext
from app.gui import thumbs
from app.gui.widgets import MediaCard
from app.gui.pages.base import Page, line_input, multiline_input, muted, page_header, primary, secondary, surface


class SearchPage(Page):
    page_id = "search"

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(ctx, parent)
        self.setObjectName("page_search")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(12)
        lay.addWidget(page_header(
            "Search",
            "Type a song name to search, or paste a video link to add it straight away.",
        ))
        row = QHBoxLayout()
        self.input = line_input(QLineEdit(), accessible_name="Song name or YouTube link")
        self.input.setProperty("fieldRole", "search")
        self.input.setPlaceholderText("Artist - Title, or a YouTube / YouTube Music link")
        self.input.setClearButtonEnabled(True)
        self.add_button = primary(QPushButton("Search"))
        row.addWidget(self.input, 1)
        row.addWidget(self.add_button)
        lay.addLayout(row)
        options = QHBoxLayout()
        options.addWidget(self._mode_bar())
        options.addStretch(1)
        self.hide_owned = QCheckBox("Hide songs in my library")
        self.hide_owned.setChecked(True)
        options.addWidget(self.hide_owned)
        lay.addLayout(options)
        self.status = muted(QLabel(""))
        self.status.setWordWrap(True)
        self.status.hide()
        lay.addWidget(self.status)
        self.editor = TagEditor()
        self.editor.add_requested.connect(self._add_edited)
        self.editor.closed.connect(self._close_editor)
        self.editor.albums_requested.connect(self._find_albums)
        self.editor.pictures_requested.connect(self._find_pictures)
        lay.addWidget(self.editor)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("searchResults")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        self.results_layout = QVBoxLayout(body)
        self.results_layout.setContentsMargins(0, 0, 0, 0)
        self.results_layout.setSpacing(8)
        self.owned = owned.Owned()
        self.thumbs = TaskRunner(self, max_threads=6)
        self.best = SongGrid(self._card, self.thumbs, title="Best matches", is_owned=self._owned_path,
                             action=("Add all", self._add_all))
        self.more = SongGrid(self._card, self.thumbs, title="More results", is_owned=self._owned_path, footer=True,
                             action=("Sort by length", self._sort_by_length))
        for grid in (self.best, self.more):
            self.results_layout.addWidget(grid)
            self.hide_owned.toggled.connect(grid.set_hide_owned)
        self.results_layout.addStretch(1)
        self.scroll.setWidget(body)
        body.setAutoFillBackground(False)
        self.scroll.viewport().setAutoFillBackground(False)
        lay.addWidget(self.scroll, 1)
        self._search_number = 0
        self.activity_panel = surface(QFrame())
        self.activity_panel.setObjectName("glassCard")
        activity_layout = QVBoxLayout(self.activity_panel)
        activity_layout.setContentsMargins(12, 12, 12, 12)
        activity_layout.setSpacing(0)
        self.log = multiline_input(QPlainTextEdit(), accessible_name="Search activity log")
        self.log.setProperty("fieldRole", "log")
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("What you add shows up here.")
        activity_layout.addWidget(self.log)
        self.activity_panel.setMaximumHeight(114)
        lay.addWidget(self.activity_panel)
        self.input.returnPressed.connect(self.submit)
        self.add_button.clicked.connect(self.submit)
        self.input.textChanged.connect(self._label_button)

    HINTS = {None: "Artist - Title, or a YouTube / YouTube Music link", "artist": "Artist name, or a link",
             "song": "Song name, or a link", "album": "Album name, or a link"}

    def _mode_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("segmented")
        bar.setAccessibleName("Search by")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(3)
        self.mode_buttons: dict[str, QPushButton] = {}
        for mode, label in searchlogic.MODES.items():
            button = QPushButton(label)
            button.setCheckable(True)
            button.setProperty("segment", True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAccessibleName(f"Search by {label.lower()} name")
            button.setToolTip(f"Search by {label.lower()} name. Click again to turn off.")
            button.clicked.connect(lambda checked, m=mode: self._choose_mode(m if checked else None))
            lay.addWidget(button)
            self.mode_buttons[mode] = button
        self.mode: str | None = None
        return bar

    def _choose_mode(self, mode: str | None) -> None:
        self.mode = mode
        for name, button in self.mode_buttons.items():
            button.setChecked(name == mode)
        self.input.setPlaceholderText(self.HINTS[mode])
        text = self.input.text().strip()
        if text and searchlogic.is_search(text):
            self.submit()

    def on_show(self) -> None:
        self.input.setFocus()

    def _label_button(self, text: str) -> None:
        text = text.strip()
        self.add_button.setText("Search" if not text or searchlogic.is_search(text) else "Preview" if previewlogic.is_video(text) else "Import" if playlist.is_list(text) else "Add to queue")

    def submit(self) -> None:
        text = self.input.text().strip()
        if not text:
            return
        if previewlogic.is_video(text):
            self.preview(text)
            return
        if playlist.is_list(text):
            self.import_list(text)
            return
        if not searchlogic.is_search(text):
            self.add_current()
            return
        self._close_editor()
        self._search_number += 1
        number = self._search_number
        self._show_rows([])
        self._say(f"Searching for “{text}” ...")
        mode = self.mode
        self.ctx.tasks.submit(lambda: searchlogic.run_search(text, mode=mode),
                              lambda rows: self._found(number, rows),
                              lambda exc: self._search_failed(number, exc))

    def preview(self, link: str) -> None:
        self._close_editor()
        self._search_number += 1
        number = self._search_number
        self._say("Reading the video ...")
        prefer = bool(self.ctx.service.settings.prefer_topic)
        self.ctx.tasks.submit(lambda: previewlogic.run_preview(link, prefer),
                              lambda info: self._previewed(number, info),
                              lambda exc: self._preview_failed(number, exc))

    def _previewed(self, number: int, info: dict) -> None:
        if number != self._search_number:
            return
        self._say("")
        self.scroll.hide()
        self.editor.show_track(info)

    def _preview_failed(self, number: int, exc: BaseException) -> None:
        if number == self._search_number:
            self._say(f"The video could not be read: {exc}")

    def import_list(self, link: str) -> None:
        self._close_editor()
        self._search_number += 1
        number = self._search_number
        self._say("Reading the list ...")
        self.ctx.tasks.submit(lambda: playlist.expand(link),
                              lambda found: self._listed(number, *found),
                              lambda exc: self._list_failed(number, exc))

    def _listed(self, number: int, name: str, songs: list) -> None:
        if number != self._search_number:
            return
        self._say("")
        answer = QMessageBox.question(self, "Import list", f"Add {len(songs)} songs from “{name}” to the queue?")
        if answer != QMessageBox.StandardButton.Yes:
            return
        results = self.ctx.service.add_inputs(songs)
        added = sum(1 for r in results if r.ok and r.created)
        self.log.appendPlainText(f"{name}: {added} added, {len(results) - added} already queued or not added")
        self.input.clear()
        self.ctx.notify(f"{added} songs added to the queue")

    def _list_failed(self, number: int, exc: BaseException) -> None:
        if number == self._search_number:
            self._say(f"The list could not be read: {exc}")

    def _find_albums(self, info: dict, title: str, artists: str) -> None:
        settings = self.ctx.service.settings
        self.ctx.tasks.submit(lambda: previewlogic.run_albums(info, title, artists, settings),
                              lambda options: self.editor.show_albums(info, options),
                              lambda exc: self.editor.show_albums(info, []))

    def _find_pictures(self, kind: str, info: dict, title: str, artists: str) -> None:
        settings = self.ctx.service.settings
        self.ctx.tasks.submit(lambda: previewlogic.run_pictures(kind, info, title, artists, settings),
                              lambda found: self.editor.show_pictures(kind, info, found),
                              lambda exc: self.editor.show_pictures(kind, info, []))

    def _close_editor(self) -> None:
        self.editor.hide()
        self.scroll.show()

    def _add_edited(self, link: str, tags: dict) -> None:
        pictures = tags.pop("pictures", None)
        options = {"tags": tags, "pictures": pictures, "artist_picture": True if pictures and "artist" in pictures else None}
        result = self.ctx.service.add_inputs([link], options)[0]
        if not result.ok:
            self._say(f"Not added: {result.error}")
            return
        if not result.created:
            self._say("Already in the queue, so your changes were not applied. Remove it there first.")
            return
        self.log.appendPlainText(f"added to the queue: {tags.get('title') or link}")
        self.input.clear()
        self._say("")
        self._close_editor()

    def _say(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def _found(self, number: int, rows: list) -> None:
        if number != self._search_number:
            return
        self._show_rows(rows)
        if not rows:
            self._say("Nothing found. Check the spelling, try the Japanese name, or paste a link.")
        else:
            self._say("Only weak matches. Check them before adding." if rows[0].weak else "")

    def _search_failed(self, number: int, exc: BaseException) -> None:
        if number == self._search_number:
            self._say(f"The search did not work: {exc}")

    @property
    def cards(self) -> list[MediaCard]:
        return self.best.cards + self.more.cards

    def _owned_path(self, row) -> str | None:
        return self.owned.find(row.video_id, row.title, row.artist)

    def _show_rows(self, rows: list) -> None:
        if rows:
            self.owned = owned.load(self.ctx.service)
        self.best.set_rows([r for r in rows if not r.more])
        self.more.set_rows([r for r in rows if r.more])

    def _card(self, row, runner) -> MediaCard:
        tags = f"{row.badge} · Best match" if row.best else row.badge
        card = MediaCard(row.title, row.artist, " · ".join(p for p in (tags, row.detail) if p), artwork_size=48,
                         motion_allowed=self.ctx.motion_enabled)
        path = self._owned_path(row)
        if path:
            card.layout().addWidget(muted(QLabel("In library")))
            button = secondary(QPushButton("Play"))
            button.setAccessibleName(f"Play {row.title} from your library")
            button.clicked.connect(lambda _checked=False, p=path: self.ctx.play([p]))
        else:
            button = secondary(QPushButton("Add"))
            button.setAccessibleName(f"Add {row.title} by {row.artist} ({row.badge}) to the queue")
            button.setToolTip("Add to queue")
            button.clicked.connect(lambda _checked=False, r=row, b=button: self._add_row(r, b))
        card.layout().addWidget(button)
        edit = secondary(QPushButton("Edit"))
        edit.setAccessibleName(f"Edit the tags of {row.title} before adding")
        edit.setToolTip("Edit tags before adding")
        edit.clicked.connect(lambda _checked=False, r=row: self.preview(r.link))
        card.layout().addWidget(edit)
        thumbs.load_into(card, row.video_id, runner)
        return card

    def _add_all(self, grid: SongGrid) -> None:
        rows = [r for r in grid.visible_rows() if not self._owned_path(r)]
        if not rows:
            return
        results = self.ctx.service.add_inputs([r.link for r in rows])
        added = sum(1 for r in results if r.ok and r.created)
        self.log.appendPlainText(f"{added} added to the queue, {len(results) - added} already queued or not added")

    def _sort_by_length(self, grid: SongGrid) -> None:
        grid.set_rows(sorted(grid.rows, key=lambda r: r.seconds or float("inf")))

    def _add_row(self, row, button: QPushButton) -> None:
        result = self.ctx.service.add_inputs([row.link])[0]
        if not result.ok:
            self.log.appendPlainText(f"not added: {result.error}")
            return
        self.log.appendPlainText(f"{'added to' if result.created else 'already in'} the queue: {row.title}")
        button.setText("Added")
        button.setEnabled(False)

    def add_current(self) -> list:
        text = self.input.text().strip()
        if not text:
            return []
        results = self.ctx.service.add_inputs([text])
        for r in results:
            if not r.ok:
                self.log.appendPlainText(f"not added: {r.error}")
            elif r.created:
                self.log.appendPlainText(f"added to the queue: {r.input}")
            else:
                self.log.appendPlainText(f"already in the queue: {r.input}")
        if any(r.ok for r in results):
            self.input.clear()
            self.ctx.notify("Added to the queue")
        return results
