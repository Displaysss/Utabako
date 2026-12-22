from __future__ import annotations

import json
import logging
import os
import re
import shutil
from dataclasses import MISSING, asdict, dataclass, fields
from pathlib import Path

from app.core import paths

log = logging.getLogger(__name__)

SCHEMA_VERSION = 2

CHOICES: dict[str, tuple[str, ...]] = {
    "density": ("comfortable", "compact"),
    "sidebar_side": ("left", "right"),
    "theme": ("dark", "light", "system", "auto"),
    "font": ("inter", "space_grotesk", "noto_sans_jp", "rounded"),
    "animations": ("system", "on", "off"),
    "lyrics_mode": ("jp", "romaji", "jp_romaji", "en", "both"),
    "embed_format": ("compatible", "standard", "plain"),
    "audio_format": ("mp3", "m4a"),
    "whisper_model": ("auto", "tiny", "base", "small", "medium", "large"),
    "log_level": ("DEBUG", "INFO", "WARNING", "ERROR"),
}


RANGES: dict[str, tuple[float, float]] = {
    "corner_radius": (0, 28),
    "http_timeout": (1, 120),
    "http_retries": (0, 10),
    "http_cache_hours": (0, 720),
    "cover_max_px": (200, 3000),
    "artist_picture_max_px": (100, 1500),
    "cover_jpeg_quality": (60, 100),
    "max_concurrent_downloads": (1, 4),
    "queue_max_attempts": (1, 10),
    "queue_retry_delay": (1, 600),
    "sync_min_confidence": (0, 1),
    "background_blur": (0, 40),
    "background_dim": (0, 0.8),
    "panel_opacity": (0, 1),
    "font_size": (11, 20),
    "auto_light_from": (0, 23),
    "auto_dark_from": (0, 23),
}

PANEL_OPACITY_MIN = 0.25
_HEX = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def normalize_hex(raw: object) -> str:
    m = _HEX.match(str(raw).strip())
    if not m:
        raise SettingsError(f"{raw!r} is not a colour; write it like #34d9c8")
    digits = m.group(1).lower()
    if len(digits) == 3:
        digits = "".join(ch * 2 for ch in digits)
    return "#" + digits


class SettingsError(ValueError):
    pass


@dataclass
class Settings:
    schema_version: int = SCHEMA_VERSION
    theme: str = "dark"
    output_dir: str = ""
    lyrics_mode: str = "jp_romaji"
    embed_format: str = "compatible"
    audio_format: str = "mp3"
    ffmpeg_path: str = ""
    embed_artist_picture: bool = False
    album_artist_from_credit: bool = True
    cover_max_px: int = 1000
    artist_picture_max_px: int = 500
    cover_jpeg_quality: int = 90
    cover_square_crop: bool = True
    prefer_topic: bool = True
    auto_sync: bool = True
    whisper_model: str = "auto"
    sync_min_confidence: float = 0.5
    single_album_suffix: bool = False
    log_level: str = "INFO"
    http_timeout: float = 25.0
    http_retries: int = 3
    http_cache_hours: int = 24
    max_concurrent_downloads: int = 2
    queue_max_attempts: int = 3
    background_image: str = ""
    background_blur: int = 18
    background_dim: float = 0.25
    page_backgrounds: str = ""
    queue_retry_delay: float = 30.0
    accent: str = "#34d9c8"
    panel_opacity: float = 0.0
    background_glows: str = ""
    font: str = "inter"
    font_size: int = 14
    auto_light_from: int = 7
    auto_dark_from: int = 19
    corner_radius: int = 18
    density: str = "comfortable"
    sidebar_side: str = "left"
    animations: str = "system"

    @staticmethod
    def names() -> list[str]:
        return [f.name for f in fields(Settings) if f.name != "schema_version"]

    @staticmethod
    def coerce(key: str, raw):
        if key == "schema_version" or key not in Settings.names():
            raise SettingsError(f"unknown setting: {key}")
        default = Settings.__dataclass_fields__[key].default
        if isinstance(default, bool):
            if isinstance(raw, bool):
                return raw
            text = str(raw).strip().lower()
            if text in ("1", "true", "yes", "on"):
                return True
            if text in ("0", "false", "no", "off"):
                return False
            raise SettingsError(f"{key} must be true or false, got {raw!r}")
        if isinstance(default, (int, float)):
            try:
                num = float(str(raw).strip())
            except ValueError:
                raise SettingsError(f"{key} must be a number, got {raw!r}") from None
            lo, hi = RANGES[key]
            if not lo <= num <= hi:
                raise SettingsError(f"{key} must be between {lo:g} and {hi:g}, got {raw!r}")
            if key == "panel_opacity" and 0 < num < PANEL_OPACITY_MIN:
                raise SettingsError(f"{key} must be 0 (the mode's own) or between {PANEL_OPACITY_MIN:g} and 1, got {raw!r}")
            if isinstance(default, int) and num != int(num):
                raise SettingsError(f"{key} must be a whole number, got {raw!r}")
            return int(num) if isinstance(default, int) else num
        value = str(raw).strip()
        if key == "accent":
            return normalize_hex(value)
        if key == "background_glows":
            if not value:
                return ""
            parts = [x for x in re.split(r"[,\s]+", value) if x]
            if len(parts) != 3:
                raise SettingsError(f"{key} needs three colours like #34d9c8,#ff78aa,#7870ff (or nothing), got {raw!r}")
            return ",".join(normalize_hex(x) for x in parts)
        if key in CHOICES:
            if key == "log_level":
                value = value.upper()
            else:
                value = value.lower()
            if value not in CHOICES[key]:
                raise SettingsError(f"{key} must be one of {', '.join(CHOICES[key])}, got {raw!r}")
        return value

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Settings":
        s = cls()
        for key in cls.names():
            if key in data:
                try:
                    setattr(s, key, cls.coerce(key, data[key]))
                except SettingsError as exc:
                    log.warning("ignoring invalid setting (%s); using default", exc)
        return s

    def resolved_output_dir(self) -> Path:
        return Path(self.output_dir) if self.output_dir else paths.default_output_dir()


def migrate(data: dict) -> dict:
    data = dict(data)
    version = data.get("schema_version", 0)
    if version < 1:
        version = 1
        data["schema_version"] = 1
    if version < 2:
        data["schema_version"] = 2
    return data


def load(path: Path | None = None) -> Settings:
    path = path or paths.settings_path()
    if not path.exists():
        return Settings()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("top level is not an object")
    except (OSError, ValueError) as exc:
        backup = path.with_suffix(".json.bad")
        try:
            shutil.copyfile(path, backup)
        except OSError:
            pass
        log.warning("settings file unreadable (%s); using defaults, backup at %s", exc, backup)
        return Settings()
    return Settings.from_dict(migrate(raw))


def save(settings: Settings, path: Path | None = None) -> Path:
    path = path or paths.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(settings.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return path
