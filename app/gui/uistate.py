from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from app.core import paths
from app.gui.nav import DEFAULT_PAGE, valid_page

log = logging.getLogger(__name__)


@dataclass
class UiState:
    page: str = DEFAULT_PAGE
    geometry: str = ""
    maximized: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def state_path() -> Path:
    return paths.data_dir() / "ui_state.json"


def load(path: Path | str | None = None) -> UiState:
    p = Path(path) if path else state_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except FileNotFoundError:
        return UiState()
    except (OSError, ValueError) as exc:
        log.warning("ui_state.json ignored (%s)", exc)
        return UiState()
    geometry = data.get("geometry")
    return UiState(page=valid_page(data.get("page")), geometry=geometry if isinstance(geometry, str) else "",
                   maximized=bool(data.get("maximized", False)))


def save(state: UiState, path: Path | str | None = None) -> bool:
    p = Path(path) if path else state_path()
    tmp = p.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(state.to_dict(), indent=2), encoding="utf-8")
        os.replace(tmp, p)
        return True
    except OSError as exc:
        log.warning("could not save ui_state.json: %s", exc)
        return False
