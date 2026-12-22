from __future__ import annotations

import base64
import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol
from urllib.parse import urlparse

from app import __version__
from app.core.cache import Cache

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}
DEFAULT_INTERVALS = {
    "lrclib.net": 0.3,
    "vocaloidlyrics.miraheze.org": 0.4,
    "vocadb.net": 0.5,
    "musicbrainz.org": 1.1,
    "itunes.apple.com": 3.0,
    "coverartarchive.org": 0.3,
}
MAX_IMAGE_BYTES = 25 * 1024 * 1024


class HttpError(Exception):
    def __init__(self, status: int, url: str, message: str = ""):
        self.status, self.url = status, url
        super().__init__(f"HTTP {status} for {url}" + (f": {message}" if message else ""))


class TransportError(Exception):
    pass


@dataclass
class RawResponse:
    status: int
    headers: dict
    text: str
    content: bytes = b""


def is_binary(headers: dict) -> bool:
    kind = {k.lower(): v for k, v in (headers or {}).items()}.get("content-type", "").lower()
    return kind.startswith(("image/", "application/octet-stream"))


class Transport(Protocol):
    def send(self, method: str, url: str, params: dict | None, headers: dict, timeout: float) -> RawResponse: ...
    def close(self) -> None: ...


class HttpxTransport:
    def __init__(self) -> None:
        import httpx

        self._httpx = httpx
        self._client = httpx.Client(follow_redirects=True)

    def send(self, method, url, params, headers, timeout) -> RawResponse:
        try:
            r = self._client.request(method, url, params=params, headers=headers, timeout=timeout)
        except self._httpx.TransportError as exc:
            raise TransportError(str(exc) or type(exc).__name__) from exc
        headers = {k.lower(): v for k, v in r.headers.items()}
        if is_binary(headers):
            return RawResponse(r.status_code, headers, "", r.content)
        return RawResponse(r.status_code, headers, r.text)

    def close(self) -> None:
        self._client.close()


class RecordingTransport:

    def __init__(self, inner: Transport, folder) -> None:
        from pathlib import Path

        self._inner, self._folder, self._n = inner, Path(folder), 0
        self._folder.mkdir(parents=True, exist_ok=True)

    def send(self, method, url, params, headers, timeout) -> RawResponse:
        raw = self._inner.send(method, url, params, headers, timeout)
        self._n += 1
        record = {"method": method, "url": url, "params": params or {}, "status": raw.status, "text": raw.text}
        if raw.content:
            record["content_b64"] = base64.b64encode(raw.content).decode("ascii")
        path = self._folder / f"{self._n:03d}.json"
        path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        return raw

    def close(self) -> None:
        self._inner.close()


class ReplayTransport:

    @staticmethod
    def _key(url: str, params: dict | None) -> str:
        return json.dumps([url, params or {}], sort_keys=True, ensure_ascii=False)

    def __init__(self, folder) -> None:
        from pathlib import Path

        self._responses: dict[str, RawResponse] = {}
        self.misses: list[str] = []
        for path in sorted(Path(folder).glob("*.json")):
            rec = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(rec, dict) or "url" not in rec:
                continue
            self._responses[self._key(rec["url"], rec.get("params"))] = RawResponse(
                rec.get("status", 200), {}, rec.get("text", ""), base64.b64decode(rec["content_b64"]) if rec.get("content_b64") else b""
            )

    def __len__(self) -> int:
        return len(self._responses)

    def send(self, method, url, params, headers, timeout) -> RawResponse:
        hit = self._responses.get(self._key(url, params))
        if hit is None:
            self.misses.append(self._key(url, params))
            return RawResponse(404, {}, "")
        return hit

    def close(self) -> None:
        pass


@dataclass
class Response:
    status: int
    text: str
    url: str
    from_cache: bool = False

    def json(self) -> Any:
        try:
            return json.loads(self.text)
        except ValueError as exc:
            raise HttpError(self.status, self.url, f"invalid JSON ({exc})") from exc


class HttpClient:
    def __init__(
        self,
        transport: Transport | None = None,
        cache: Cache | None = None,
        timeout: float = 25.0,
        retries: int = 3,
        backoff: float = 0.5,
        user_agent: str | None = None,
        intervals: dict[str, float] | None = None,
        default_interval: float = 0.0,
        max_wait: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._transport = transport
        self.cache = cache
        self.timeout, self.retries, self.backoff = timeout, retries, backoff
        self.user_agent = user_agent or f"Utabako/{__version__} (personal use)"
        self.intervals = DEFAULT_INTERVALS if intervals is None else intervals
        self.default_interval, self.max_wait = default_interval, max_wait
        self._sleep, self._clock = sleep, clock
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls, settings, cache: Cache | None = None, **kw) -> "HttpClient":
        return cls(cache=cache, timeout=settings.http_timeout, retries=settings.http_retries, **kw)

    def _get_transport(self) -> Transport:
        if self._transport is None:
            self._transport = HttpxTransport()
        return self._transport

    def _throttle(self, host: str) -> None:
        interval = self.intervals.get(host, self.default_interval)
        if interval <= 0:
            return
        with self._lock:
            now = self._clock()
            wait = self._last.get(host, -1e9) + interval - now
            if wait > 0:
                self._sleep(wait)
                now += wait
            self._last[host] = now

    @staticmethod
    def _cache_key(url: str, params: dict | None) -> str:
        raw = url + "?" + json.dumps(params or {}, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def _retry_after(headers: dict) -> float | None:
        value = {k.lower(): v for k, v in headers.items()}.get("retry-after")
        try:
            return max(0.0, float(value)) if value is not None else None
        except ValueError:
            return None

    def _request(self, url: str, params: dict | None, headers: dict | None, none_on_404: bool) -> RawResponse | None:
        host = urlparse(url).hostname or ""
        hdrs = {"User-Agent": self.user_agent, **(headers or {})}
        for attempt in range(self.retries + 1):
            self._throttle(host)
            last_try = attempt == self.retries
            try:
                raw = self._get_transport().send("GET", url, params, hdrs, self.timeout)
            except TransportError as exc:
                if last_try:
                    raise HttpError(0, url, str(exc)) from exc
                log.warning("network error on %s (%s); retry %d", url, exc, attempt + 1)
                self._sleep(min(self.backoff * 2**attempt, self.max_wait))
                continue
            if 200 <= raw.status < 300:
                return raw
            if raw.status == 404 and none_on_404:
                return None
            if raw.status in RETRY_STATUS and not last_try:
                wait = self._retry_after(raw.headers)
                if wait is None:
                    wait = self.backoff * 2**attempt
                log.warning("HTTP %s on %s; retry %d in %.1fs", raw.status, url, attempt + 1, min(wait, self.max_wait))
                self._sleep(min(wait, self.max_wait))
                continue
            raise HttpError(raw.status, url)
        raise HttpError(0, url, "retries exhausted")

    def get(
        self,
        url: str,
        params: dict | None = None,
        headers: dict | None = None,
        ttl: float | None = None,
        none_on_404: bool = False,
    ) -> Response | None:
        key = self._cache_key(url, params)
        if ttl and self.cache is not None:
            hit = self.cache.get("http_cache", key)
            if hit is not None:
                return Response(hit["status"], hit["text"], url, from_cache=True)
        raw = self._request(url, params, headers, none_on_404)
        if raw is None:
            return None
        if ttl and self.cache is not None:
            self.cache.put("http_cache", key, {"status": raw.status, "text": raw.text}, ttl=ttl)
        return Response(raw.status, raw.text, url)

    def get_bytes(self, url: str, headers: dict | None = None, none_on_404: bool = False, max_bytes: int = MAX_IMAGE_BYTES) -> bytes | None:
        raw = self._request(url, None, headers, none_on_404)
        if raw is None:
            return None
        data = raw.content or raw.text.encode("latin-1", errors="ignore")
        if len(data) > max_bytes:
            raise HttpError(raw.status, url, f"file too large ({len(data)} bytes)")
        return data

    def get_json(self, url: str, **kw) -> Any | None:
        resp = self.get(url, **kw)
        return None if resp is None else resp.json()

    def get_text(self, url: str, **kw) -> str | None:
        resp = self.get(url, **kw)
        return None if resp is None else resp.text

    def close(self) -> None:
        if self._transport is not None:
            self._transport.close()

    def __enter__(self) -> "HttpClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
