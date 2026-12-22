from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from app.gui.context import AppContext
from app.gui.nav import PageDef


class Page(QWidget):

    page_id = ""

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx

    def on_show(self) -> None:
        pass

    def on_hide(self) -> None:
        pass


def heading(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("pageHeading")
    return label


def muted(label: QLabel) -> QLabel:
    label.setProperty("role", "muted")
    return label


def primary(button: QPushButton) -> QPushButton:
    button.setProperty("variant", "primary")
    return button


def secondary(button: QPushButton) -> QPushButton:
    button.setProperty("variant", "secondary")
    return button


def surface(frame: QFrame) -> QFrame:
    frame.setProperty("panel", True)
    return frame


def line_input(field: QLineEdit, *, accessible_name: str | None = None) -> QLineEdit:
    field.setMinimumHeight(38)
    if accessible_name:
        field.setAccessibleName(accessible_name)
    return field


def multiline_input(field: QPlainTextEdit, *, accessible_name: str | None = None) -> QPlainTextEdit:
    field.setMinimumHeight(88)
    if accessible_name:
        field.setAccessibleName(accessible_name)
    return field


def page_header(title: str, subtitle: str = "") -> QWidget:
    header = QFrame()
    header.setObjectName("pageHeader")
    layout = QVBoxLayout(header)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    layout.addWidget(heading(title))
    if subtitle:
        description = muted(QLabel(subtitle))
        description.setObjectName("pageSubtitle")
        description.setWordWrap(True)
        layout.addWidget(description)
    return header


class PlaceholderPage(Page):
    def __init__(self, definition: PageDef, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(ctx, parent)
        self.page_id = definition.id
        self.setObjectName(f"page_{definition.id}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.addWidget(page_header(definition.label, definition.blurb))
        text = muted(QLabel(f"This page is built in step {definition.built_in_step}."))
        text.setWordWrap(True)
        text.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(text, 1)
