from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import shutil
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class PhoneLink:
    def __init__(self, folder, store: Path, reader=read_tags) -> None:
        self._folder = folder
        self._store = Path(store)
        self._reader = reader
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
        server = ThreadingHTTPServer((host, port), _Handler)
        server.daemon_threads = True
        server.link = self
        self._server = server
        threading.Thread(target=server.serve_forever, name="phonelink", daemon=True).start()

    def stop(self) -> None:
        server, self._server = self._server, None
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
            key = hashlib.sha1(path.relative_to(folder).as_posix().encode()).hexdigest()[:16]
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

    def path_of(self, key: str) -> Path | None:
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
        if not self._local() or self.path != "/pair":
            return self._json(404, {"error": "not found"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1024:
                raise ValueError
            code = str(json.loads(self.rfile.read(length))["code"])
        except (ValueError, KeyError, TypeError):
            return self._json(400, {"error": "bad request"})
        token = self.server.link.pair(code)
        if token is None:
            return self._json(403, {"error": "wrong or expired code"})
        self._json(200, {"token": token, "name": socket.gethostname()})

    def do_GET(self) -> None:
        link = self.server.link
        if not self._local():
            return self._json(404, {"error": "not found"})
        token = self.headers.get("Authorization", "").removeprefix("Bearer ")
        if not link.allows(token):
            return self._json(401, {"error": "not paired"})
        if self.path == "/songs":
            return self._json(200, {"songs": link.songs()})
        parts = self.path.strip("/").split("/")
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
        _shared = PhoneLink(service.output_dir, service.data_dir() / "phonelink.json")
    return _shared
