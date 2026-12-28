from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import random
import re
import secrets
import shutil
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from app.core.download_options import MP3_QUALITIES
from app.core.phonesync import SyncDesk

log = logging.getLogger(__name__)

PORT = 47800
CODE_SECONDS = 120
CODE_TRIES = 5
EXTENSIONS = (".mp3", ".m4a")


def read_tags(path: str):
    from app.core.tagger.files import handler_for

    return handler_for(path).read(path)


def lrc_of(tags) -> str:
    from app.core.lyrics.lrc import format_timestamp

    if tags.lyrics and any(line.lstrip().startswith("[") and line.lstrip()[1:2].isdigit()
                           for line in tags.lyrics.splitlines()):
        return tags.lyrics
    return "\n".join(f"[{format_timestamp(ms / 1000)}]{text.strip()}" for text, ms in tags.synced or [])


def local_addresses() -> list[str]:
    found: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))
            found.append(probe.getsockname()[0])
    except OSError:
        pass
    try:
        found += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    return [a for a in dict.fromkeys(found) if not a.startswith("127.")]


def _key(path: Path, folder: Path) -> str:
    return hashlib.sha1(path.relative_to(folder).as_posix().encode()).hexdigest()[:16]


class Desk:
    def __init__(self, service, backend=None) -> None:
        self._service = service
        self._backend = backend
        self._cache: dict[tuple[str, str], list] = {}
        self._charts = backend
        self._home: tuple[float, dict] | None = None

    def _ytm(self):
        from app.core.meta import ytm

        if self._backend is None:
            self._backend = ytm.RealBackend()
        return self._backend

    def albums(self, text: str) -> list[dict]:
        from app.core.meta import ytm

        return ytm.search_albums(self._ytm(), text)

    def album(self, browse_id: str) -> list[dict]:
        from app.core.meta import ytm

        return self._rows(ytm.album_tracks(self._ytm(), browse_id))

    def home(self) -> dict:
        from app.core.meta import ytm

        if self._home and time.monotonic() - self._home[0] < 3600:
            return self._home[1]
        if self._charts is None:
            self._charts = ytm.RealBackend(location="JP")
        try:
            explore = self._charts.get_explore() or {}
        except Exception:
            log.warning("new releases failed", exc_info=True)
            explore = {}
        try:
            top = self._rows(ytm.top_songs(self._charts, explore, "JP"))
        except Exception:
            log.warning("top songs failed", exc_info=True)
            top = []
        found = {"top": top, "releases": ytm.new_releases(explore)}
        if not found["top"] and not found["releases"]:
            raise RuntimeError("nothing to show")
        if found["top"] and found["releases"]:
            self._home = (time.monotonic(), found)
        return found

    def _find(self, text: str, kind: str = "songs") -> list:
        from app.core.meta import ytm

        key = (kind, text.casefold())
        if key not in self._cache:
            found = ytm.search_songs(self._ytm(), text, limit=20, kind=kind)
            if len(self._cache) >= 100:
                self._cache.clear()
            self._cache[key] = found
        return self._cache[key]

    @staticmethod
    def _rows(found) -> list[dict]:
        rows = {}
        for meta in found:
            if meta.video_id:
                minutes = f"{int(meta.duration) // 60}:{int(meta.duration) % 60:02d}" if meta.duration else ""
                rows.setdefault(meta.video_id, {
                    "id": meta.video_id, "title": meta.title, "artist": meta.artist_line,
                    "detail": " · ".join(p for p in (meta.album, minutes) if p), "cover": meta.cover_url or ""})
        return list(rows.values())

    def search(self, text: str) -> list[dict]:
        from app.core.meta import links

        link = links.parse_link(text)
        if link.kind == "video" and link.video_id:
            return [{"id": link.video_id, "title": "YouTube link", "artist": "", "detail": link.video_id}]
        if link.kind != "text":
            return []
        return self._rows(self._find(text) or self._find(text, "videos"))

    def discover(self, artists: list[str], have: list[str]) -> list[dict]:
        from app.core.models import normalize_text

        def one(artist):
            try:
                return self._rows(self._find(artist))
            except Exception:
                log.warning("discover search failed for %s", artist, exc_info=True)
                return None

        if not artists:
            return []
        with ThreadPoolExecutor(max_workers=3) as pool:
            groups = list(pool.map(one, artists[:6]))
        if all(g is None for g in groups):
            raise RuntimeError("discover search failed")
        owned = {normalize_text(t) for t in have}
        fresh = [[r for r in g if normalize_text(r["title"]) not in owned] for g in groups if g]
        for group in fresh:
            random.shuffle(group)
        mixed = {}
        for turn in range(max((len(g) for g in fresh), default=0)):
            for group in fresh:
                if turn < len(group):
                    mixed.setdefault(group[turn]["id"], group[turn])
        return list(mixed.values())[:30]

    def add(self, video_id: str, quality: str = "") -> int:
        from app.core.download.queue import input_key
        from app.core.models import JobState

        for row in self._service.jobs((JobState.DONE,), newest_first=True):
            if (input_key(row.input) == f"v:{video_id}" and row.path.lower().endswith(EXTENSIONS)
                    and Path(row.path).is_file() and Path(row.path).is_relative_to(self._service.output_dir())):
                return row.id
        options = {"format": "mp3", "quality": quality} if quality in MP3_QUALITIES else None
        result = self._service.add_inputs([f"https://music.youtube.com/watch?v={video_id}"], options)[0]
        if not result.ok:
            raise ValueError(result.error)
        return int(result.job.id)

    def job(self, job_id: int):
        return self._service.job(job_id)


class _Server(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class PhoneLink:
    def __init__(self, folder, store: Path, reader=read_tags, desk=None, syncer=None) -> None:
        self._folder = folder
        self._store = Path(store)
        self._reader = reader
        self.desk = desk
        self.syncer = syncer
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._code = ""
        self._code_until = 0.0
        self._tries = 0
        self._tags: dict[str, tuple[float, dict]] = {}
        self._paths: dict[str, Path] = {}
        data = self._load()
        self.enabled = bool(data.get("enabled", False))
        self._tokens: list[str] = list(data.get("tokens", []))

    def _load(self) -> dict:
        try:
            data = json.loads(self._store.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        self._store.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._store.with_suffix(".tmp")
        tmp.write_text(json.dumps({"enabled": self.enabled, "tokens": self._tokens}), encoding="utf-8")
        os.replace(tmp, self._store)

    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def port(self) -> int:
        return self._server.server_address[1] if self._server else PORT

    @property
    def paired(self) -> int:
        return len(self._tokens)

    def set_enabled(self, on: bool) -> None:
        if on:
            self.start()
        else:
            self.stop()
        self.enabled = on
        self._save()

    def start(self, host: str = "0.0.0.0", port: int = PORT) -> None:
        if self._server is not None:
            return
        server = _Server((host, port), _Handler)
        server.link = self
        self._server = server
        threading.Thread(target=server.serve_forever, name="phonelink", daemon=True).start()

    def stop(self) -> None:
        server, self._server = self._server, None
        if self.syncer is not None:
            self.syncer.stop()
        self._code = ""
        if server is not None:
            server.shutdown()
            server.server_close()

    def new_code(self) -> str:
        with self._lock:
            self._code = f"{secrets.randbelow(1_000_000):06d}"
            self._code_until = time.monotonic() + CODE_SECONDS
            self._tries = 0
            return self._code

    def pair(self, code: str) -> str | None:
        with self._lock:
            if not self._code or time.monotonic() > self._code_until:
                return None
            self._tries += 1
            good = hmac.compare_digest(code.encode(), self._code.encode())
            if good or self._tries >= CODE_TRIES:
                self._code = ""
            if not good:
                return None
            token = secrets.token_urlsafe(32)
            self._tokens.append(_digest(token))
            self._save()
            return token

    def allows(self, token: str) -> bool:
        digest = _digest(token)
        return any(hmac.compare_digest(digest, known) for known in self._tokens)

    def forget(self) -> None:
        with self._lock:
            self._tokens = []
            self._code = ""
            self._save()

    def songs(self) -> list[dict]:
        folder = Path(self._folder())
        files = []
        for root, dirs, names in os.walk(folder):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            files += [Path(root) / n for n in names if n.lower().endswith(EXTENSIONS) and not n.startswith(".")]
        found, paths, used = [], {}, set()
        for path in sorted(files, key=lambda p: p.relative_to(folder).as_posix()):
            try:
                stat = path.stat()
                info = self._info(path, stat.st_mtime)
            except Exception:
                log.warning("phone link skipped %s", path, exc_info=True)
                continue
            key = _key(path, folder)
            name, n = path.name, 1
            while name.casefold() in used:
                n += 1
                name = f"{path.stem} ({n}){path.suffix}"
            used.add(name.casefold())
            paths[key] = path
            found.append({"id": key, "name": name, "size": stat.st_size, **info})
        with self._lock:
            self._paths = paths
        return found

    def _info(self, path: Path, mtime: float) -> dict:
        cached = self._tags.get(str(path))
        if cached and cached[0] == mtime:
            return cached[1]
        tags = self._reader(str(path))
        info = {"title": tags.title or path.stem, "artist": tags.artist or "", "lyrics": bool(lrc_of(tags))}
        self._tags[str(path)] = (mtime, info)
        return info

    def job(self, job_id: int) -> dict | None:
        row = self.desk.job(job_id)
        if row is None:
            return None
        song = ""
        if row.state == "done" and row.path.lower().endswith(EXTENSIONS):
            try:
                song = _key(Path(row.path), Path(self._folder()))
            except ValueError:
                pass
        return {"id": row.id, "title": row.title, "artist": row.artist, "state": row.state,
                "percent": row.percent, "error": row.error, "song": song}

    def path_of(self, key: str) -> Path | None:
        with self._lock:
            path = self._paths.get(key)
        if path is None:
            self.songs()
            with self._lock:
                path = self._paths.get(key)
        return path if path and path.is_file() else None

    def lyrics_of(self, path: Path) -> str:
        return lrc_of(self._reader(str(path)))


class _Handler(BaseHTTPRequestHandler):
    timeout = 30

    def log_message(self, fmt, *args) -> None:
        log.debug("phone link: " + fmt, *args)

    def _send(self, status: int, body: bytes, kind: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data: dict) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def _local(self) -> bool:
        address = ipaddress.ip_address(self.client_address[0])
        return address.is_private or address.is_loopback

    def do_POST(self) -> None:
        if not self._local() or self.path not in ("/pair", "/jobs", "/sync", "/discover"):
            return self._json(404, {"error": "not found"})
        if self.path != "/pair" and not self._allowed():
            return self._json(401, {"error": "not paired"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= (262144 if self.path in ("/sync", "/discover") else 1024):
                raise ValueError
            body = json.loads(self.rfile.read(length))
            if self.path == "/discover":
                return self._discover(body)
            if self.path == "/sync":
                return self._sync_new(body)
            value = str(body["code" if self.path == "/pair" else "id"])
        except (ValueError, KeyError, TypeError):
            return self._json(400, {"error": "bad request"})
        if self.path == "/jobs":
            return self._queue(value, str(body.get("quality", "")))
        code = value
        token = self.server.link.pair(code)
        if token is None:
            return self._json(403, {"error": "wrong or expired code"})
        self._json(200, {"token": token, "name": socket.gethostname()})

    def _allowed(self) -> bool:
        return self.server.link.allows(self.headers.get("Authorization", "").removeprefix("Bearer "))

    def _queue(self, video_id: str, quality: str = "") -> None:
        desk = self.server.link.desk
        if desk is None or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            return self._json(400, {"error": "bad request"})
        try:
            job_id = desk.add(video_id, quality) if quality in MP3_QUALITIES else desk.add(video_id)
        except Exception:
            log.warning("phone link could not queue %s", video_id, exc_info=True)
            return self._json(500, {"error": "could not queue the song"})
        self._json(200, {"id": job_id})

    def _search(self, text: str) -> None:
        desk = self.server.link.desk
        if desk is None or not text.strip() or len(text) > 300:
            return self._json(400, {"error": "bad request"})
        try:
            found = desk.search(text.strip())
        except Exception:
            log.warning("phone link search failed", exc_info=True)
            return self._json(502, {"error": "search failed"})
        self._json(200, {"songs": found})

    def _albums(self, text: str) -> None:
        desk = self.server.link.desk
        if desk is None or not text.strip() or len(text) > 300:
            return self._json(400, {"error": "bad request"})
        try:
            found = desk.albums(text.strip())
        except Exception:
            log.warning("phone link album search failed", exc_info=True)
            return self._json(502, {"error": "search failed"})
        self._json(200, {"songs": found})

    def _album(self, browse_id: str) -> None:
        desk = self.server.link.desk
        if desk is None or not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", browse_id):
            return self._json(400, {"error": "bad request"})
        try:
            found = desk.album(browse_id)
        except Exception:
            log.warning("phone link could not open album %s", browse_id, exc_info=True)
            return self._json(502, {"error": "could not open the album"})
        self._json(200, {"songs": found})

    def _discover_home(self) -> None:
        desk = self.server.link.desk
        if desk is None:
            return self._json(400, {"error": "bad request"})
        try:
            found = desk.home()
        except Exception:
            log.warning("phone link home failed", exc_info=True)
            return self._json(502, {"error": "could not get the charts"})
        self._json(200, found)

    def _job(self, number: str) -> None:
        link = self.server.link
        found = link.job(int(number)) if link.desk and number.isdecimal() and len(number) < 12 else None
        if found is None:
            return self._json(404, {"error": "no such job"})
        self._json(200, found)

    def _discover(self, body) -> None:
        desk = self.server.link.desk
        artists, have = body.get("artists"), body.get("have", [])
        if desk is None or not isinstance(artists, list) or not isinstance(have, list):
            return self._json(400, {"error": "bad request"})
        try:
            found = desk.discover([str(a)[:100] for a in artists[:6]], [str(t) for t in have])
        except Exception:
            log.warning("phone link discover failed", exc_info=True)
            return self._json(502, {"error": "search failed"})
        self._json(200, {"songs": found})

    def _sync_new(self, body) -> None:
        syncer = self.server.link.syncer
        try:
            duration = float(body.get("duration") or 0) or None
            key = syncer.create(str(body["name"]), str(body.get("title", ""))[:300], str(body.get("artist", ""))[:300],
                                str(body.get("lyrics", "")), duration)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            return self._json(400, {"error": str(exc)})
        self._json(200, {"id": key})

    def do_PUT(self) -> None:
        parts = self.path.strip("/").split("/")
        syncer = self.server.link.syncer
        if not self._local() or len(parts) != 2 or parts[0] != "sync" or syncer is None:
            return self._json(404, {"error": "not found"})
        if not self._allowed():
            return self._json(401, {"error": "not paired"})
        length = self.headers.get("Content-Length", "")
        if not length.isdecimal() or not syncer.receive(parts[1], self.rfile, int(length)):
            return self._json(400, {"error": "upload refused"})
        self._json(200, {})

    def do_GET(self) -> None:
        link = self.server.link
        if not self._local():
            return self._json(404, {"error": "not found"})
        if not self._allowed():
            return self._json(401, {"error": "not paired"})
        if self.path == "/songs":
            return self._json(200, {"songs": link.songs()})
        url = urlsplit(self.path)
        if url.path == "/search":
            return self._search(parse_qs(url.query).get("q", [""])[0])
        if url.path == "/home":
            return self._discover_home()
        if url.path == "/albums":
            return self._albums(parse_qs(url.query).get("q", [""])[0])
        parts = self.path.strip("/").split("/")
        if len(parts) == 2 and parts[0] == "album":
            return self._album(parts[1])
        if len(parts) == 2 and parts[0] == "sync" and link.syncer:
            found = link.syncer.status(parts[1])
            return self._json(200, found) if found else self._json(404, {"error": "no such job"})
        if len(parts) == 2 and parts[0] == "jobs":
            return self._job(parts[1])
        if len(parts) != 3 or parts[0] != "song":
            return self._json(404, {"error": "not found"})
        path = link.path_of(parts[1])
        if path is None:
            return self._json(404, {"error": "no such song"})
        if parts[2] == "lyrics":
            try:
                text = link.lyrics_of(path)
            except Exception:
                return self._json(500, {"error": "could not read the lyrics"})
            return self._send(200, text.encode("utf-8"), "text/plain; charset=utf-8")
        if parts[2] != "file":
            return self._json(404, {"error": "not found"})
        with path.open("rb") as handle:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(os.fstat(handle.fileno()).st_size))
            self.end_headers()
            shutil.copyfileobj(handle, self.wfile)


_shared: PhoneLink | None = None


def shared(service) -> PhoneLink:
    global _shared
    if _shared is None:
        _shared = PhoneLink(service.output_dir, service.data_dir() / "phonelink.json", desk=Desk(service),
                            syncer=SyncDesk(service))
    return _shared
