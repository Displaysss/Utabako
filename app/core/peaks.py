from __future__ import annotations

import array
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

RATE, PER_SECOND = 8000, 50


def reduce(pcm: bytes) -> bytes:
    samples = array.array("h", pcm[: len(pcm) // 2 * 2])
    step = RATE // PER_SECOND
    return bytes(min(255, max(map(abs, samples[i:i + step])) >> 7) for i in range(0, len(samples), step))


def load(path: str, cache_dir: Path, ffmpeg: str | None = None) -> bytes:
    exe = shutil.which("ffmpeg")
    if ffmpeg:
        p = Path(ffmpeg)
        exe = str(p / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")) if p.is_dir() else str(p)
    if not exe:
        return b""
    try:
        key = f"{path}|{os.path.getsize(path)}|{os.path.getmtime(path)}"
        cached = cache_dir / (hashlib.sha1(key.encode()).hexdigest() + ".peaks")
        if cached.is_file():
            return cached.read_bytes()
        run = subprocess.run([exe, "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"],
                             capture_output=True, timeout=120,
                             creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        if run.returncode:
            return b""
        peaks = reduce(run.stdout)
        cache_dir.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(peaks)
        return peaks
    except (OSError, subprocess.SubprocessError):
        return b""
