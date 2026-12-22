import os
import runpy
import sys

HELPERS = {"--sync-worker": "app.core.sync.worker", "--romaji-worker": "app.core.lyrics.romaji_process"}


def use_updated_ytdlp() -> None:
    from pathlib import Path

    from app.core import paths
    from app.core.download.tools import is_newer

    def version(folder) -> str | None:
        try:
            return (Path(folder) / "yt_dlp" / "version.py").read_text(encoding="utf-8").split("__version__ = ")[1].split("'")[1]
        except (OSError, IndexError):
            return None

    updated = paths.data_dir() / "pylib"
    if is_newer(version(updated), version(getattr(sys, "_MEIPASS", ""))):
        sys.path.insert(0, str(updated))


def run() -> int:
    if sys.stdout is None:
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
    if sys.argv[1:2] and sys.argv[1] in HELPERS:
        for stream in (sys.stdin, sys.stdout):
            stream.reconfigure(encoding="utf-8")
        runpy.run_module(HELPERS[sys.argv.pop(1)], run_name="__main__")
        return 0
    use_updated_ytdlp()
    from app.cli.main import main

    return main(sys.argv[1:] or ["gui"])


if __name__ == "__main__":
    sys.exit(run())
