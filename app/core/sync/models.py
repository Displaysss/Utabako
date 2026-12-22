from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ModelSpec:
    name: str
    file: str
    size_mb: int
    ram_gb: int
    note: str


SPECS: dict[str, ModelSpec] = {s.name: s for s in (
    ModelSpec("tiny", "tiny.pt", 75, 1, "fastest, rough timings"),
    ModelSpec("base", "base.pt", 142, 1, "fast; fine for clear vocals"),
    ModelSpec("small", "small.pt", 466, 2, "good balance for songs"),
    ModelSpec("medium", "medium.pt", 1500, 5, "slow on a CPU, best used with a GPU"),
    ModelSpec("large", "large-v3.pt", 2900, 10, "best, needs a strong GPU"),
)}
ALIASES = {"large-v3": "large", "large-v2": "large"}
AUTO = "auto"


def canonical(name: str) -> str:
    name = (name or "").strip().lower()
    name = ALIASES.get(name, name)
    if name not in SPECS:
        raise ValueError(f"unknown model {name!r}; choose one of {', '.join(SPECS)}")
    return name


def total_ram_gb() -> float | None:
    try:
        if sys.platform == "win32":
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong), ("avail", ctypes.c_ulonglong),
                            ("totalpf", ctypes.c_ulonglong), ("availpf", ctypes.c_ulonglong), ("totalv", ctypes.c_ulonglong),
                            ("availv", ctypes.c_ulonglong), ("availext", ctypes.c_ulonglong)]

            st = Status()
            st.length = ctypes.sizeof(st)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return None
            return round(st.total / 1024 ** 3, 1)
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    return round(int(line.split()[1]) / 1024 ** 2, 1)
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3, 1)
    except Exception:
        return None


def recommend(ram_gb: float | None, gpu: bool = False) -> str:
    if ram_gb is None:
        return "base"
    if ram_gb < 4:
        return "tiny"
    if ram_gb < 8:
        return "base"
    if ram_gb < 16 and not gpu:
        return "small"
    return "medium" if gpu else "small"


def resolve_model(setting: str, ram_gb: float | None = None, gpu: bool = False) -> str:
    if (setting or AUTO).lower() == AUTO:
        return recommend(total_ram_gb() if ram_gb is None else ram_gb, gpu)
    return canonical(setting)


@dataclass(frozen=True)
class Installed:
    name: str
    path: Path
    size: int


def path_of(models_dir: str | Path, name: str) -> Path:
    return Path(models_dir) / SPECS[canonical(name)].file


def installed(models_dir: str | Path) -> list[Installed]:
    out = []
    for spec in SPECS.values():
        p = Path(models_dir) / spec.file
        if p.is_file():
            out.append(Installed(spec.name, p, p.stat().st_size))
    return out


def is_installed(models_dir: str | Path, name: str) -> bool:
    return path_of(models_dir, name).is_file()


def delete(models_dir: str | Path, name: str) -> int:
    p = path_of(models_dir, name)
    freed = 0
    for target in (p, p.with_name(p.name + ".part")):
        if target.is_file():
            freed += target.stat().st_size
            target.unlink()
    return freed
