from __future__ import annotations

import os
import sys
from pathlib import Path

from app import APP_NAME

PROJECT_ROOT = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2]


def helper_exe() -> str:
    return str(Path(sys.executable).with_name("utabako-helper" + Path(sys.executable).suffix))


def is_portable() -> bool:
    return (PROJECT_ROOT / "portable.flag").exists()


def data_dir() -> Path:
    override = os.environ.get("UTABAKO_HOME")
    if override:
        p = Path(override)
    elif is_portable():
        p = PROJECT_ROOT / "data"
    elif sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        p = Path(base) / APP_NAME
    elif sys.platform == "darwin":
        p = Path.home() / "Library" / "Application Support" / APP_NAME
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        p = Path(base) / APP_NAME.lower()
    p.mkdir(parents=True, exist_ok=True)
    return p


def settings_path() -> Path:
    return data_dir() / "settings.json"


def cache_path() -> Path:
    return data_dir() / "cache.db"


def models_dir() -> Path:
    p = data_dir() / "models"
    p.mkdir(parents=True, exist_ok=True)
    return p


def backgrounds_dir() -> Path:
    p = data_dir() / "backgrounds"
    p.mkdir(parents=True, exist_ok=True)
    return p


def art_dir() -> Path:
    p = data_dir() / "art"
    p.mkdir(parents=True, exist_ok=True)
    return p


def log_dir() -> Path:
    p = data_dir() / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def default_output_dir() -> Path:
    return Path.home() / "Music" / APP_NAME


def palettes_path() -> Path:
    return data_dir() / "palettes.json"
