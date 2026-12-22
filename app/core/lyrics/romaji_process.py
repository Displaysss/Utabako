from __future__ import annotations

import json
import subprocess
import sys
import threading

from app.core import paths


def command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [paths.helper_exe(), "--romaji-worker"]
    return [sys.executable, "-X", "utf8", "-m", "app.core.lyrics.romaji_process"]


class ProcessReader:
    def __init__(self) -> None:
        self._child: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def convert(self, text: str) -> str:
        with self._lock:
            if self._child is None or self._child.poll() is not None:
                self._child = subprocess.Popen(
                    command(), cwd=paths.PROJECT_ROOT,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self._child.stdin.write(json.dumps(text) + "\n")
            self._child.stdin.flush()
            answer = self._child.stdout.readline()
            if not answer:
                raise RuntimeError("the romaji helper stopped")
            return json.loads(answer)

    def close(self) -> None:
        with self._lock:
            child, self._child = self._child, None
        if child is None:
            return
        try:
            child.stdin.close()
            child.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            child.kill()
            child.wait()
        finally:
            child.stdout.close()


def serve() -> None:
    from app.core.lyrics.romaji import KakasiReader

    reader = KakasiReader()
    for line in sys.stdin:
        try:
            answer = reader.convert(json.loads(line))
        except Exception:
            answer = ""
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    serve()
