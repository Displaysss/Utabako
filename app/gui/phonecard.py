from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from app.core import phonelink
from app.gui.pages.base import muted, secondary, surface


class PhoneCard(QFrame):
    def __init__(self, ctx, parent=None) -> None:
        super().__init__(parent)
        surface(self)
        self.link = phonelink.shared(ctx.service)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(10)
        self.toggle = QCheckBox("Let my iPhone get and download songs over home Wi-Fi")
        self.toggle.setChecked(self.link.enabled)
        lay.addWidget(self.toggle)
        row = QHBoxLayout()
        self.code_button = secondary(QPushButton("Show pairing code"))
        self.forget_button = secondary(QPushButton("Forget paired phones"))
        row.addWidget(self.code_button)
        row.addWidget(self.forget_button)
        row.addStretch(1)
        lay.addLayout(row)
        self.status = muted(QLabel(""))
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.status)
        self.toggle.clicked.connect(self._switch)
        self.code_button.clicked.connect(self._code)
        self.forget_button.clicked.connect(self._forget)
        self._known = self.link.paired
        self._until = 0.0
        self._watch = QTimer(self)
        self._watch.setSingleShot(True)
        self._watch.setInterval(2000)
        self._watch.timeout.connect(self._check)
        self._show()

    def _check(self) -> None:
        if self.link.paired != self._known:
            self._show()
        elif time.monotonic() < self._until:
            self._watch.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._show()

    def _address(self) -> str:
        return " or ".join(f"{a}:{self.link.port}" for a in phonelink.local_addresses()) or "not on a network"

    def _show(self, text: str = "") -> None:
        self._known = self.link.paired
        self.code_button.setEnabled(self.link.running)
        self.forget_button.setEnabled(self.link.paired > 0)
        state = f"On at {self._address()}. Paired phones: {self.link.paired}." if self.link.running else "Off."
        self.status.setText(text or state)

    def _switch(self, on: bool) -> None:
        try:
            self.link.set_enabled(on)
        except OSError as exc:
            self.toggle.setChecked(False)
            return self._show(f"Could not start: {exc}")
        self._show()

    def _code(self) -> None:
        code = self.link.new_code()
        self._show(f"On your iPhone, enter address {self._address()} and code {code}. The code lasts 2 minutes.")
        self.forget_button.setEnabled(True)
        self._until = time.monotonic() + phonelink.CODE_SECONDS
        self._watch.start()

    def _forget(self) -> None:
        self.link.forget()
        self._show()
