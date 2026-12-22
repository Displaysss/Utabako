from __future__ import annotations

import logging
import json
import os
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QResizeEvent
from PySide6.QtWidgets import (QBoxLayout, QButtonGroup, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QSlider, QVBoxLayout, QWidget)

from app.core import paths
from app.core.settings import SettingsError
from app.core import themefile
from app.gui.widgets import round_popup
from app.gui.colorpicker import ColorPicker
from app.gui.context import AppContext
from app.gui.pages.base import muted, secondary, surface
from app.gui import motion
from app.gui.theme import albumcolor, appearance, background, tokens
from app.gui.widgets import FlowLayout, PresetButton, SwatchButton

log = logging.getLogger(__name__)

MODE_LABELS = (("dark", "Dark"), ("light", "Light"), ("system", "System"), ("auto", "Auto by time"))
MOTION_LABELS = (("system", "Follow Windows"), ("on", "On"), ("off", "Off"))
PICTURE_FILTER = "Pictures (*.png *.jpg *.jpeg *.webp *.bmp *.gif);;All files (*)"


def chip(text: str) -> QPushButton:
    b = QPushButton(text)
    b.setProperty("chip", True)
    b.setCheckable(True)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    return b


def section_title(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("sectionTitle")
    return label


def group_title(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("groupTitle")
    return label


class SliderRow(QWidget):

    changed = Signal(int)

    def __init__(self, caption: str, low: int, high: int, fmt: Callable[[int], str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fmt = fmt
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        head = QHBoxLayout()
        head.addWidget(QLabel(caption))
        head.addStretch(1)
        self.value_label = muted(QLabel(""))
        head.addWidget(self.value_label)
        lay.addLayout(head)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(low, high)
        self.slider.setAccessibleName(caption)
        lay.addWidget(self.slider)
        self.slider.valueChanged.connect(self._moved)
        self.value_label.setText(fmt(self.slider.value()))

    def _moved(self, value: int) -> None:
        self.value_label.setText(self._fmt(value))
        self.changed.emit(value)

    def set_value(self, value: int) -> None:
        if self.slider.isSliderDown():
            return
        self.slider.blockSignals(True)
        self.slider.setValue(value)
        self.slider.blockSignals(False)
        self.value_label.setText(self._fmt(self.slider.value()))

    @property
    def value(self) -> int:
        return self.slider.value()


class AppearancePanel(QWidget):
    COMMIT_MS = 120
    SUGGESTIONS = 4

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName("appearancePanel")
        self._pending: dict[str, object] = {}
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(self.COMMIT_MS)
        self._timer.timeout.connect(self.commit)
        self._palettes = albumcolor.PaletteCache(paths.palettes_path())
        self._suggested_for: str | None = None
        self.suggest_swatches: list[SwatchButton] = []
        self._build()
        ctx.bridge.settings_changed.connect(self._settings_changed)
        self.sync()

    def _panel(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        frame = surface(QFrame())
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(16)
        lay.addWidget(section_title(title))
        return frame, lay

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("appearanceBody")
        scroll.setWidget(body)
        body.setAutoFillBackground(False)
        scroll.viewport().setAutoFillBackground(False)
        outer.addWidget(scroll)
        self._scroll = scroll
        self._cols = QBoxLayout(QBoxLayout.Direction.LeftToRight, body)
        self._cols.setContentsMargins(0, 0, 12, 0)
        self._cols.setSpacing(14)
        self._theme_panel = self._build_theme_panel()
        self._fine_panel = self._build_fine_panel()
        self._cols.addWidget(self._theme_panel, 1)
        self._cols.addWidget(self._fine_panel, 1)

    def _build_theme_panel(self) -> QFrame:
        frame, lay = self._panel("Theme")

        lay.addWidget(group_title("Presets"))
        row = QHBoxLayout()
        row.setSpacing(8)
        self.preset_buttons: dict[str, PresetButton] = {}
        for p in appearance.PRESETS:
            b = PresetButton(p.label, p.swatch, f"{p.label}: {p.mode} mode, accent {p.accent}")
            b.clicked.connect(lambda _checked=False, key=p.key: self.apply_preset(key))
            row.addWidget(b, 1)
            self.preset_buttons[p.key] = b
        lay.addLayout(row)

        lay.addWidget(group_title("Accent colour"))
        row = FlowLayout(spacing=10)
        self.accent_swatches: dict[str, SwatchButton] = {}
        for name, hexcolor in tokens.ACCENTS.items():
            sw = SwatchButton(hexcolor, name)
            sw.clicked.connect(lambda _checked=False, c=hexcolor: self.change_now(accent=c))
            row.addWidget(sw)
            self.accent_swatches[hexcolor] = sw
        self.custom_chip = chip("Custom ...")
        self.custom_chip.clicked.connect(self.pick_custom_accent)
        row.addWidget(self.custom_chip)
        lay.addLayout(row)
        self.suggest_box = QWidget()
        self.suggest_layout = QHBoxLayout(self.suggest_box)
        self.suggest_layout.setContentsMargins(0, 0, 0, 0)
        self.suggest_layout.setSpacing(10)
        self.suggest_layout.addWidget(muted(QLabel("From your picture")))
        self.suggest_layout.addStretch(1)
        self.suggest_box.hide()
        lay.addWidget(self.suggest_box)

        lay.addWidget(group_title("Background"))
        row = FlowLayout(spacing=8)
        self.choose_image_button = secondary(QPushButton("Choose image ..."))
        self.remove_image_button = secondary(QPushButton("Remove image"))
        self.choose_image_button.clicked.connect(self.choose_image)
        self.remove_image_button.clicked.connect(lambda: self.change_now(background_image=""))
        row.addWidget(self.choose_image_button)
        row.addWidget(self.remove_image_button)
        lay.addLayout(row)
        self.image_label = muted(QLabel(""))
        self.image_label.setWordWrap(True)
        lay.addWidget(self.image_label)

        lay.addWidget(group_title("Mode"))
        row = FlowLayout(spacing=6)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_buttons: dict[str, QPushButton] = {}
        for key, label in MODE_LABELS:
            b = chip(label)
            b.clicked.connect(lambda _checked=False, k=key: self.change_now(theme=k))
            self.mode_group.addButton(b)
            row.addWidget(b)
            self.mode_buttons[key] = b
        lay.addLayout(row)
        self.auto_hint = muted(QLabel(""))
        self.auto_hint.setWordWrap(True)
        lay.addWidget(self.auto_hint)
        lay.addStretch(1)
        return frame

    def _build_fine_panel(self) -> QFrame:
        frame, lay = self._panel("Fine tuning")

        lay.addWidget(group_title("Glass"))
        self.opacity_row = SliderRow("Panel opacity", int(tokens.OPACITY_RANGE[0] * 100), int(tokens.OPACITY_RANGE[1] * 100), lambda v: f"{v}%")
        self.blur_row = SliderRow("Blur", 0, 40, lambda v: f"{v} px")
        self.dim_row = SliderRow("Background dim", 0, 80, lambda v: f"{v}%")
        self.opacity_row.changed.connect(lambda v: self.queue_change(panel_opacity=round(v / 100, 2)))
        self.blur_row.changed.connect(lambda v: self.queue_change(background_blur=v))
        self.dim_row.changed.connect(lambda v: self.queue_change(background_dim=round(v / 100, 2)))
        for r in (self.opacity_row, self.blur_row, self.dim_row):
            lay.addWidget(r)
        note = muted(QLabel("Blur and dim apply to a background picture. The picture is blurred once and kept, so the window stays light."))
        note.setWordWrap(True)
        lay.addWidget(note)

        lay.addWidget(group_title("Type"))
        row = FlowLayout(spacing=6)
        self.font_group = QButtonGroup(self)
        self.font_group.setExclusive(True)
        self.font_buttons: dict[str, QPushButton] = {}
        for key, (label, _body, _heading) in tokens.FONT_CHOICES.items():
            b = chip(label)
            b.clicked.connect(lambda _checked=False, k=key: self.change_now(font=k))
            self.font_group.addButton(b)
            row.addWidget(b)
            self.font_buttons[key] = b
        lay.addLayout(row)
        self.font_note = muted(QLabel(""))
        self.font_note.setWordWrap(True)
        lay.addWidget(self.font_note)
        self.size_row = SliderRow("Text size", *tokens.FONT_PX_RANGE, lambda v: f"{v} px")
        self.size_row.changed.connect(lambda v: self.queue_change(font_size=v))
        lay.addWidget(self.size_row)

        lay.addWidget(group_title("Motion"))
        row = FlowLayout(spacing=6)
        self.motion_group = QButtonGroup(self)
        self.motion_group.setExclusive(True)
        self.motion_buttons: dict[str, QPushButton] = {}
        for key, label in MOTION_LABELS:
            b = chip(label)
            b.setAccessibleName(f"Animations: {label}")
            b.clicked.connect(lambda _checked=False, k=key: self.change_now(animations=k))
            self.motion_group.addButton(b)
            row.addWidget(b)
            self.motion_buttons[key] = b
        lay.addLayout(row)
        self.motion_note = muted(QLabel(""))
        self.motion_note.setWordWrap(True)
        lay.addWidget(self.motion_note)

        lay.addWidget(group_title("Layout"))
        self.layout_buttons: dict[tuple[str, str], QPushButton] = {}
        for key, label, choices in (("sidebar_side", "Sidebar", ("left", "right")), ("density", "Density", ("comfortable", "compact"))):
            row = FlowLayout(spacing=6)
            group = QButtonGroup(self)
            for value in choices:
                b = chip(value.capitalize())
                b.setAccessibleName(f"{label}: {value}")
                b.clicked.connect(lambda _checked=False, k=key, v=value: self.change_now(**{k: v}))
                group.addButton(b)
                row.addWidget(b)
                self.layout_buttons[key, value] = b
            lay.addWidget(muted(QLabel(label)))
            lay.addLayout(row)
        self.radius_row = SliderRow("Corner roundness", 0, 28, lambda v: f"{v} px")
        self.radius_row.changed.connect(lambda v: self.queue_change(corner_radius=v))
        lay.addWidget(self.radius_row)

        lay.addWidget(group_title("Background for one page"))
        row = FlowLayout(spacing=6)
        self.page_box = round_popup(QComboBox())
        self.page_box.setAccessibleName("Page")
        for key in themefile.PAGES:
            self.page_box.addItem(key.capitalize(), key)
        self.page_choose = secondary(QPushButton("Choose picture ..."))
        self.page_clear = secondary(QPushButton("Use the main one"))
        for widget in (self.page_box, self.page_choose, self.page_clear):
            row.addWidget(widget)
        lay.addLayout(row)
        self.page_note = muted(QLabel(""))
        lay.addWidget(self.page_note)
        self.page_box.activated.connect(lambda _i: self._show_page_picture())
        self.page_choose.clicked.connect(self.choose_page_image)
        self.page_clear.clicked.connect(lambda: self.set_page_image(""))

        lay.addWidget(group_title("Theme file"))
        row = FlowLayout(spacing=6)
        for label, action in (("Export ...", self.export_theme), ("Import ...", self.import_theme)):
            button = secondary(QPushButton(label))
            button.clicked.connect(lambda _checked=False, a=action: a())
            row.addWidget(button)
        lay.addLayout(row)

        lay.addStretch(1)
        self.reset_button = secondary(QPushButton("Reset appearance"))
        self.reset_button.clicked.connect(lambda: self.change_now(**appearance.reset_changes()))
        lay.addWidget(self.reset_button)
        return frame

    @property
    def stacked(self) -> bool:
        return self._cols.direction() == QBoxLayout.Direction.TopToBottom

    def _arrange_columns(self) -> None:
        needed = self._theme_panel.minimumSizeHint().width() + self._fine_panel.minimumSizeHint().width() + self._cols.spacing()
        available = self.width() - self._cols.contentsMargins().right() - 12
        direction = QBoxLayout.Direction.TopToBottom if available < needed else QBoxLayout.Direction.LeftToRight
        if direction != self._cols.direction():
            self._cols.setDirection(direction)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._arrange_columns()

    def apply_preset(self, key: str) -> None:
        self.change_now(**appearance.preset_changes(key))

    def queue_change(self, **changes: object) -> None:
        self._pending.update(changes)
        self._timer.start()

    def change_now(self, **changes: object) -> None:
        self._pending.update(changes)
        self.commit()

    def commit(self) -> None:
        self._timer.stop()
        changes, self._pending = self._pending, {}
        if changes:
            try:
                self.ctx.service.update_settings(**changes)
            except SettingsError as exc:
                self.ctx.notify(str(exc))
        self.sync()

    def pick_custom_accent(self) -> None:
        color = ColorPicker.get_color(QColor(self.ctx.service.settings.accent), self, "Accent colour")
        if color.isValid():
            self.change_now(accent=color.name())
        else:
            self.sync()

    def _show_page_picture(self) -> None:
        picture = themefile.page_pictures(self.ctx.service.settings.page_backgrounds).get(self.page_box.currentData(), "")
        self.page_note.setText(f"Picture: {Path(picture).name}" if picture else "Uses the main background.")
        self.page_clear.setEnabled(bool(picture))

    def set_page_image(self, path: str) -> None:
        pages = themefile.page_pictures(self.ctx.service.settings.page_backgrounds)
        pages.pop(self.page_box.currentData(), None)
        if path:
            pages[self.page_box.currentData()] = path
        self.change_now(page_backgrounds=json.dumps(pages) if pages else "")

    def choose_page_image(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(self, "Choose a background picture", "", PICTURE_FILTER)
        if not path:
            return
        problem = background.check_picture(path)
        if problem:
            self.ctx.notify(problem)
        else:
            self.set_page_image(str(Path(path)))

    def export_theme(self) -> None:
        path, _filter = QFileDialog.getSaveFileName(self, "Export theme", "my-theme.utheme", "Utabako theme (*.utheme)")
        if not path:
            return
        try:
            themefile.export_theme(self.ctx.service.settings, Path(path))
            self.ctx.notify("Theme saved")
        except OSError as exc:
            self.ctx.notify(f"The theme was not saved: {exc}")

    def import_theme(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(self, "Import theme", "", "Utabako theme (*.utheme)")
        if not path:
            return
        try:
            self.change_now(**themefile.import_theme(Path(path)))
        except (SettingsError, OSError) as exc:
            self.ctx.notify(str(exc))

    def choose_image(self) -> None:
        current = self.ctx.service.settings.background_image
        start = os.path.dirname(current) if current else QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
        path, _filter = QFileDialog.getOpenFileName(self, "Choose a background picture", start, PICTURE_FILTER)
        if not path:
            return
        problem = background.check_picture(path)
        if problem:
            self.ctx.notify(problem)
            return
        self.change_now(background_image=str(Path(path)))

    def _settings_changed(self, event) -> None:
        if self._pending:
            return
        if appearance.APPEARANCE_KEYS & set(event.keys):
            self.sync()

    def _mode_shown(self) -> str:
        theme = self.ctx.theme
        if theme is not None:
            return theme.current_mode
        return "light" if self.ctx.service.settings.theme == "light" else "dark"

    def sync(self) -> None:
        st = self.ctx.service.settings
        current_preset = appearance.matching_preset(st)
        for key, b in self.preset_buttons.items():
            b.setChecked(key == current_preset)
        self._mark_accent(st.accent)
        self.mode_buttons[st.theme].setChecked(True)
        self.auto_hint.setVisible(st.theme == "auto")
        self.auto_hint.setText(f"Light from {st.auto_light_from:02d}:00 until {st.auto_dark_from:02d}:00, dark the rest of the day. "
                               "Change the hours with: python run.py settings set auto_dark_from 20")
        opacity = st.panel_opacity if st.panel_opacity > 0 else tokens.default_opacity(self._mode_shown())
        self.opacity_row.set_value(round(opacity * 100))
        self.blur_row.set_value(st.background_blur)
        self.dim_row.set_value(round(st.background_dim * 100))
        self.size_row.set_value(st.font_size)
        self.radius_row.set_value(st.corner_radius)
        for (key, value), button in self.layout_buttons.items():
            button.setChecked(getattr(st, key) == value)
        self.font_buttons[st.font].setChecked(True)
        installed = self.ctx.theme.installed_families() if self.ctx.theme is not None else None
        if tokens.font_available(st.font, installed):
            self.font_note.hide()
        else:
            label = tokens.FONT_CHOICES[st.font][0]
            self.font_note.setText(f"{label} is not installed on this computer, so a fall-back font is used. Install it and restart Utabako.")
            self.font_note.show()
        self.motion_buttons[st.animations].setChecked(True)
        reduced = st.animations == "system" and not motion.system_allows_animation()
        self.motion_note.setText("Windows has animations turned off, so Utabako stays still. Choose On to move anyway." if reduced else "")
        self.motion_note.setVisible(reduced)
        image = st.background_image
        self.remove_image_button.setEnabled(bool(image))
        self.image_label.setText(f"Picture: {Path(image).name}" if image else "The design's gradient. Presets change its colours.")
        self.image_label.setToolTip(image)
        self._refresh_suggestions(image)
        self._show_page_picture()

    def _mark_accent(self, accent: str) -> None:
        accent = accent.lower()
        known = False
        for sw in [*self.accent_swatches.values(), *self.suggest_swatches]:
            on = sw.color_hex.lower() == accent
            known = known or on
            sw.setChecked(on)
        self.custom_chip.setChecked(not known)
        self.custom_chip.setText("Custom ..." if known else f"Custom  {accent}")

    def _refresh_suggestions(self, image: str) -> None:
        if image == self._suggested_for:
            return
        self._suggested_for = image
        self._set_suggestions([])
        if not image:
            return
        cache, count = self._palettes, self.SUGGESTIONS
        self.ctx.tasks.submit(lambda: cache.accents_for(image, count=count),
                              lambda colors, img=image: self._got_suggestions(img, colors),
                              lambda exc: log.debug("no accent suggestions: %s", exc))

    def _got_suggestions(self, image: str, colors: list[str]) -> None:
        if image != self._suggested_for:
            return
        self._set_suggestions(colors)
        self._mark_accent(self.ctx.service.settings.accent)

    def _set_suggestions(self, colors: list[str]) -> None:
        for sw in self.suggest_swatches:
            self.suggest_layout.removeWidget(sw)
            sw.deleteLater()
        self.suggest_swatches = []
        for color in colors:
            sw = SwatchButton(color, "From your picture")
            sw.clicked.connect(lambda _checked=False, c=color: self.change_now(accent=c))
            self.suggest_layout.insertWidget(self.suggest_layout.count() - 1, sw)
            self.suggest_swatches.append(sw)
        self.suggest_box.setVisible(bool(colors))
