from __future__ import annotations

import hashlib
import io
import json
import shutil
import urllib.request
import zipfile

from app.core import paths
from app.core.download import tools, ytdlp


def _get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as answer:
        return answer.read()


def _wheel(name: str, version: str | None = None, get=_get) -> tuple[bytes, dict]:
    data = json.loads(get(f"https://pypi.org/pypi/{name}/{version + '/' if version else ''}json"))
    entry = next(u for u in data["urls"] if u["filename"].endswith("-none-any.whl"))
    blob = get(entry["url"])
    if hashlib.sha256(blob).hexdigest() != entry["digests"]["sha256"]:
        raise RuntimeError(f"the download of {name} is damaged")
    return blob, data["info"]


def update(*, get=_get) -> str:
    before = ytdlp.ytdlp_version()
    blob, info = _wheel("yt-dlp", get=get)
    if before and not tools.is_newer(info["version"], before):
        return f"yt-dlp {before} is already the newest."
    wheels = [blob]
    for need in info.get("requires_dist") or []:
        if need.startswith("yt-dlp-ejs=="):
            wheels.append(_wheel("yt-dlp-ejs", need.split("==")[1].split(";")[0].strip(), get=get)[0])
    target = paths.data_dir() / "pylib"
    new = target.with_name("pylib.new")
    shutil.rmtree(new, ignore_errors=True)
    for wheel in wheels:
        with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
            archive.extractall(new)
    shutil.rmtree(target, ignore_errors=True)
    new.rename(target)
    return f"yt-dlp {info['version']} installed. Restart Utabako to use it."
