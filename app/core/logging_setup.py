from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.core import paths

_MARK = "_utabako_handler"


def shutdown_logging() -> None:
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, _MARK, False):
            root.removeHandler(h)
            h.close()


def setup_logging(level: str = "INFO", directory: Path | None = None) -> Path:
    directory = directory or paths.log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    logfile = directory / "utabako.log"
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, _MARK, False):
            root.removeHandler(h)
            h.close()
    fh = RotatingFileHandler(logfile, maxBytes=512_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    ch = logging.StreamHandler()
    ch.setLevel(logging.WARNING)
    ch.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    for h in (fh, ch):
        setattr(h, _MARK, True)
        root.addHandler(h)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    return logfile
