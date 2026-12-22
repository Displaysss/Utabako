from __future__ import annotations

import importlib.util
import shutil
import sys

MIN_PYTHON = (3, 10)

LIBS = {
    "httpx": ("httpx", "1.2"),
    "mutagen": ("mutagen", "3"),
    "pykakasi": ("pykakasi", "2.5"),
    "yt_dlp": ("yt-dlp", "6"),
    "ytmusicapi": ("ytmusicapi", "5"),
    "PIL": ("Pillow", "4.4"),
    "stable_whisper": ("stable-ts", "7"),
    "PySide6": ("PySide6", "8"),
}


def check_python(version=None) -> tuple[str, str]:
    v = version or sys.version_info[:3]
    text = ".".join(str(x) for x in v)
    if tuple(v[:2]) >= MIN_PYTHON:
        return "OK", f"Python {text}"
    return "FAIL", f"Python {text} (need {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer)"


def check_ffmpeg() -> tuple[str, str]:
    from app.core.download import tools

    info = tools.find_ffmpeg()
    if info.found:
        return ("WARN" if info.note else "OK"), f"ffmpeg {info.version or ''} found: {info.path} ({info.source})" + (f"; {info.note}" if info.note else "")
    return "WARN", "ffmpeg not found (needed for downloads; on Windows: winget install ffmpeg)"


JS_RUNTIMES = ("deno", "node", "bun", "qjs", "quickjs")


def check_js_runtime() -> tuple[str, str]:
    if importlib.util.find_spec("yt_dlp") is None:
        return "WARN", "JavaScript runtime not checked (yt-dlp is not installed)"
    found = next((name for name in JS_RUNTIMES if shutil.which(name)), None)
    ejs = importlib.util.find_spec("yt_dlp_ejs") is not None
    if found == "deno" and ejs:
        return "OK", "JavaScript runtime for YouTube: deno + yt-dlp-ejs"
    if found and found != "deno":
        return "WARN", f"only {found} found: Utabako tells yt-dlp to use it; Deno is the recommended one (winget install DenoLand.Deno)"
    if not found:
        return "WARN", "no JavaScript runtime (deno) found: YouTube downloads may miss formats (Windows: winget install DenoLand.Deno)"
    return "WARN", 'yt-dlp-ejs is missing: pip install -U "yt-dlp[default]"'


def check_libs() -> list[tuple[str, str]]:
    out = []
    for mod, (pip_name, step) in LIBS.items():
        if importlib.util.find_spec(mod) is not None:
            out.append(("OK", f"{pip_name} installed"))
        else:
            out.append(("WARN", f"{pip_name} not installed (needed from step {step}: pip install {pip_name})"))
    return out


def run_checks() -> list[tuple[str, str]]:
    return [check_python(), check_ffmpeg(), check_js_runtime(), *check_libs()]


def has_failure(results) -> bool:
    return any(status == "FAIL" for status, _ in results)
