from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

PROTOCOL_VERSION = 1
MAX_LINES = 5000


def encode(message: dict) -> bytes:
    return json.dumps(message, ensure_ascii=True, separators=(",", ":"), default=str).encode("ascii") + b"\n"


def decode(line: bytes | str) -> dict | None:
    try:
        text = line.decode("utf-8", errors="replace") if isinstance(line, (bytes, bytearray)) else line
        text = text.strip()
        if not text.startswith("{"):
            return None
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


@dataclass
class AlignRequest:

    audio: str
    lines: list[str]
    language: str | None = None
    model: str = "base"
    options: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "AlignRequest":
        if not isinstance(data, dict):
            raise ValueError("the request is not an object")
        audio, lines = data.get("audio"), data.get("lines")
        if not isinstance(audio, str) or not audio:
            raise ValueError("the request has no audio file")
        if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
            raise ValueError("lines must be a list of strings")
        if not any(x.strip() for x in lines):
            raise ValueError("there is no text to align")
        if len(lines) > MAX_LINES:
            raise ValueError(f"too many lines ({len(lines)}; the limit is {MAX_LINES})")
        options = data.get("options") or {}
        if not isinstance(options, dict):
            raise ValueError("options must be an object")
        language, model = data.get("language"), data.get("model") or "base"
        return cls(audio=audio, lines=list(lines), language=language if isinstance(language, str) and language else None,
                   model=str(model), options=options)


@dataclass
class AlignedLine:

    index: int
    start: float | None
    end: float | None = None
    score: float | None = None


@dataclass
class AlignResult:
    lines: list[AlignedLine]
    confidence: float | None = None
    engine: str = ""
    model: str = ""
    duration: float | None = None
    elapsed: float = 0.0
    peak_rss_mb: float | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "AlignResult":
        lines = [AlignedLine(int(x["index"]), x.get("start"), x.get("end"), x.get("score")) for x in data.get("lines", [])]
        return cls(lines=lines, confidence=data.get("confidence"), engine=str(data.get("engine", "")), model=str(data.get("model", "")),
                   duration=data.get("duration"), elapsed=float(data.get("elapsed") or 0.0), peak_rss_mb=data.get("peak_rss_mb"),
                   notes=[str(n) for n in data.get("notes", [])])

    @property
    def placed(self) -> int:
        return sum(1 for l in self.lines if l.start is not None)

    @property
    def monotonic(self) -> bool:
        times = [l.start for l in self.lines if l.start is not None]
        return all(a <= b for a, b in zip(times, times[1:]))
