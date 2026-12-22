from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

KV_TABLES = ("http_cache", "lyrics_cache", "meta_cache")
USER_VERSION = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS http_cache   (key TEXT PRIMARY KEY, value TEXT NOT NULL, fetched_at REAL NOT NULL, ttl REAL);
CREATE TABLE IF NOT EXISTS lyrics_cache (key TEXT PRIMARY KEY, value TEXT NOT NULL, fetched_at REAL NOT NULL, ttl REAL);
CREATE TABLE IF NOT EXISTS meta_cache   (key TEXT PRIMARY KEY, value TEXT NOT NULL, fetched_at REAL NOT NULL, ttl REAL);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, state TEXT NOT NULL, input TEXT NOT NULL,
  meta_json TEXT, error TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0, not_before REAL NOT NULL DEFAULT 0,
  options_json TEXT, result_json TEXT, error_kind TEXT);
CREATE TABLE IF NOT EXISTS library (
  path TEXT PRIMARY KEY, video_id TEXT, title TEXT, artist TEXT, album TEXT,
  lyrics_state TEXT, mtime REAL);
"""


_JOB_COLUMNS_V2 = (
    ("attempts", "INTEGER NOT NULL DEFAULT 0"),
    ("not_before", "REAL NOT NULL DEFAULT 0"),
    ("options_json", "TEXT"),
    ("result_json", "TEXT"),
    ("error_kind", "TEXT"),
)


class Cache:
    def __init__(self, path: Path | str, now: Callable[[], float] = time.time):
        self._now = now
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        if str(path) != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)
        self._migrate()
        self._db.execute(f"PRAGMA user_version={USER_VERSION}")
        self._db.commit()

    def _migrate(self) -> None:
        have = {row[1] for row in self._db.execute("PRAGMA table_info(jobs)")}
        for name, decl in _JOB_COLUMNS_V2:
            if name not in have:
                self._db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {decl}")

    def query(self, sql: str, params: tuple = ()) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    def execute(self, sql: str, params: tuple = ()) -> tuple[int, int]:
        with self._lock:
            cur = self._db.execute(sql, params)
            self._db.commit()
            return cur.rowcount, cur.lastrowid or 0

    @staticmethod
    def _check(table: str) -> str:
        if table not in KV_TABLES:
            raise ValueError(f"unknown cache table: {table}")
        return table

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def __enter__(self) -> "Cache":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def put(self, table: str, key: str, value: Any, ttl: float | None = None) -> None:
        t = self._check(table)
        with self._lock:
            self._db.execute(
                f"INSERT OR REPLACE INTO {t} (key, value, fetched_at, ttl) VALUES (?,?,?,?)",
                (key, json.dumps(value, ensure_ascii=False), self._now(), ttl),
            )
            self._db.commit()

    def get(self, table: str, key: str) -> Any | None:
        t = self._check(table)
        with self._lock:
            row = self._db.execute(
                f"SELECT value, fetched_at, ttl FROM {t} WHERE key=?", (key,)
            ).fetchone()
            if row is None:
                return None
            value, fetched_at, ttl = row
            if ttl is not None and self._now() - fetched_at > ttl:
                self._db.execute(f"DELETE FROM {t} WHERE key=?", (key,))
                self._db.commit()
                return None
        return json.loads(value)

    def delete(self, table: str, key: str) -> None:
        t = self._check(table)
        with self._lock:
            self._db.execute(f"DELETE FROM {t} WHERE key=?", (key,))
            self._db.commit()

    def purge_expired(self) -> int:
        removed = 0
        with self._lock:
            for t in KV_TABLES:
                cur = self._db.execute(
                    f"DELETE FROM {t} WHERE ttl IS NOT NULL AND ? - fetched_at > ttl", (self._now(),)
                )
                removed += cur.rowcount
            self._db.commit()
        return removed

    def clear(self, table: str | None = None) -> None:
        tables = KV_TABLES if table is None else (self._check(table),)
        with self._lock:
            for t in tables:
                self._db.execute(f"DELETE FROM {t}")
            self._db.commit()

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                t: self._db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in (*KV_TABLES, "jobs", "library")
            }
