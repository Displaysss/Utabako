from __future__ import annotations

import json
import urllib.error
import urllib.request

from app import __version__
from app.core.download import tools

REPO = "Displaysss/Utabako"


def _get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Utabako", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=20) as answer:
        return answer.read()


def check(*, get=_get, current: str = __version__) -> tuple[str, str | None]:
    try:
        data = json.loads(get(f"https://api.github.com/repos/{REPO}/releases/latest"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return "No releases have been published yet.", None
        return f"Could not check: GitHub answered {exc.code}.", None
    except (OSError, ValueError):
        return "Could not check: no connection to GitHub.", None
    latest = str(data.get("tag_name", "")).lstrip("vV")
    if tools.is_newer(latest, current):
        return f"Utabako {latest} is available.", f"https://github.com/{REPO}/releases/latest"
    return f"Utabako {current} is up to date.", None
