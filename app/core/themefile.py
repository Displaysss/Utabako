from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

from app.core import paths
from app.core.settings import Settings, SettingsError

KEYS = ("theme", "accent", "panel_opacity", "font", "font_size", "background_blur", "background_dim", "background_glows",
        "corner_radius", "density", "sidebar_side")
PAGES = ("search", "discover", "queue", "library", "settings")
PICTURE_TYPES = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
MAX_PICTURE = 40 * 1024 * 1024


def page_pictures(text: str) -> dict[str, str]:
    try:
        data = json.loads(text) if text else {}
        return {k: v for k, v in data.items() if k in PAGES and isinstance(v, str) and v}
    except (ValueError, AttributeError):
        return {}


def export_theme(settings: Settings, target: Path) -> None:
    look = {k: getattr(settings, k) for k in KEYS}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        def add(picture: str) -> str:
            path = Path(picture)
            if not picture or not path.is_file() or path.suffix.lower() not in PICTURE_TYPES:
                return ""
            data = path.read_bytes()
            name = hashlib.sha1(data).hexdigest() + path.suffix.lower()
            if name not in z.namelist():
                z.writestr(name, data)
            return name

        look["background_image"] = add(settings.background_image)
        look["pages"] = {k: n for k, v in page_pictures(settings.page_backgrounds).items() if (n := add(v))}
        z.writestr("theme.json", json.dumps(look, indent=2))


def import_theme(source: Path) -> dict:
    try:
        with zipfile.ZipFile(source) as z:
            if z.getinfo("theme.json").file_size > 100_000:
                raise SettingsError("this theme file is too large")
            look = json.loads(z.read("theme.json"))
            changes = {k: Settings.coerce(k, look[k]) for k in KEYS if k in look}

            def take(name) -> str:
                if not name:
                    return ""
                suffix = Path(str(name)).suffix.lower()
                if suffix not in PICTURE_TYPES or z.getinfo(name).file_size > MAX_PICTURE:
                    raise SettingsError("this theme file has a picture that cannot be used")
                data = z.read(name)
                folder = paths.data_dir() / "themes"
                folder.mkdir(parents=True, exist_ok=True)
                out = folder / (hashlib.sha1(data).hexdigest() + suffix)
                out.write_bytes(data)
                return str(out)

            changes["background_image"] = take(look.get("background_image"))
            pages = {k: take(v) for k, v in (look.get("pages") or {}).items() if k in PAGES}
            changes["page_backgrounds"] = json.dumps(pages) if pages else ""
            return changes
    except SettingsError:
        raise
    except (OSError, KeyError, ValueError, TypeError, AttributeError, zipfile.BadZipFile) as exc:
        raise SettingsError(f"not a usable theme file: {exc}") from None
