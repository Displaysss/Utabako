from __future__ import annotations

import glob
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from app.core import paths

log = logging.getLogger(__name__)

PROBE_VIDEO_ID = "jNQXAC9IJRE"
PIP_PACKAGE = "yt-dlp[default]"
JS_PROGRAMS = (("deno", "deno"), ("node", "node"), ("bun", "bun"), ("quickjs", "qjs"))
ENVIRONMENT_KINDS = frozenset({"network", "rate_limit", "ffmpeg", "js_runtime", "disk", "missing", "bad_input", "region", "bot_check"})


@dataclass
class ToolInfo:
    name: str
    path: str | None = None
    version: str | None = None
    source: str = ""
    note: str = ""
    on_path: bool = False

    @property
    def found(self) -> bool:
        return bool(self.path)

    @property
    def location(self) -> str | None:
        if not self.path or self.on_path:
            return None
        return str(Path(self.path).parent)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["found"], d["location"] = self.found, self.location
        return d


def _exe(name: str, platform: str) -> str:
    return f"{name}.exe" if platform == "win32" else name


def candidate_dirs(kind: str, *, env: dict | None = None, platform: str | None = None, home: Path | None = None,
                   project_root: Path | None = None, data_dir: Path | None = None) -> list[tuple[Path, str]]:
    env = os.environ if env is None else env
    platform = platform or sys.platform
    home = home or Path.home()
    root = project_root or paths.PROJECT_ROOT
    data = data_dir or paths.data_dir()
    out: list[tuple[Path, str]] = []
    if kind == "ffmpeg":
        out += [(data / "tools" / "ffmpeg" / "bin", "Utabako tools folder"), (data / "tools", "Utabako tools folder"),
                (root / "tools" / "ffmpeg" / "bin", "tools folder next to run.py"), (root / "tools", "tools folder next to run.py")]
    if platform == "win32":
        local = Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local")
        out.append((local / "Microsoft" / "WinGet" / "Links", "winget"))
        if kind == "ffmpeg":
            for pattern in (str(local / "Microsoft" / "WinGet" / "Packages" / "*ffmpeg*" / "*" / "bin"),
                            str(local / "Microsoft" / "WinGet" / "Packages" / "*ffmpeg*" / "bin")):
                out += [(Path(p), "winget package") for p in sorted(glob.glob(pattern))]
            out += [(Path(r"C:\ffmpeg\bin"), "C:\\ffmpeg"), (Path(r"C:\Program Files\ffmpeg\bin"), "Program Files"),
                    (Path(env.get("ProgramData", r"C:\ProgramData")) / "chocolatey" / "bin", "chocolatey"),
                    (home / "scoop" / "shims", "scoop")]
        else:
            out += [(home / ".deno" / "bin", "Deno installer"), (home / "scoop" / "shims", "scoop"),
                    (Path(env.get("ProgramFiles", r"C:\Program Files")) / "nodejs", "Node.js installer")]
    else:
        out += [(Path("/opt/homebrew/bin"), "Homebrew"), (Path("/usr/local/bin"), "/usr/local/bin")]
        if kind == "js":
            out.append((home / ".deno" / "bin", "Deno installer"))
    return out


def _first_line(text: str) -> str:
    return (text or "").strip().splitlines()[0].strip() if (text or "").strip() else ""


def parse_ffmpeg_version(line: str) -> str | None:
    m = re.search(r"\bversion\s+(\S+)", line or "")
    return m.group(1) if m else None


def parse_js_version(line: str) -> str | None:
    m = re.search(r"v?(\d[\w.\-]*)", line or "")
    return m.group(1) if m else None


def _version_of(path: str, args: list[str], runner: Callable) -> str:
    try:
        proc = runner([path, *args], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ""
    return _first_line(proc.stdout or proc.stderr)


def _locate(program: str, setting: str, kind: str, which, isfile, platform, **kw) -> tuple[str | None, str, bool]:
    exe = _exe(program, platform)
    if setting:
        p = Path(setting)
        for cand in (p, p / exe, p / "bin" / exe):
            if isfile(str(cand)) and cand.name.lower().startswith(program.lower()):
                return str(cand), "setting", False
    found = which(program)
    if found:
        return found, "PATH", True
    for folder, label in candidate_dirs(kind, platform=platform, **kw):
        cand = folder / exe
        if isfile(str(cand)):
            return str(cand), label, False
    return None, "", False


def find_ffmpeg(setting: str = "", *, which=shutil.which, isfile=os.path.isfile, runner=subprocess.run, platform: str | None = None, **kw) -> ToolInfo:
    platform = platform or sys.platform
    path, source, on_path = _locate("ffmpeg", setting, "ffmpeg", which, isfile, platform, **kw)
    if not path:
        return ToolInfo("ffmpeg", note="not found; Windows: winget install ffmpeg, or put it in the Utabako tools folder, or set ffmpeg_path")
    info = ToolInfo("ffmpeg", path, parse_ffmpeg_version(_version_of(path, ["-version"], runner)), source, on_path=on_path)
    probe = Path(path).with_name(_exe("ffprobe", platform))
    if not isfile(str(probe)) and not (on_path and which("ffprobe")):
        info.note = "ffprobe was not found next to ffmpeg; yt-dlp needs both to convert audio"
    return info


def find_js_runtime(*, which=shutil.which, isfile=os.path.isfile, runner=subprocess.run, platform: str | None = None, **kw) -> ToolInfo:
    platform = platform or sys.platform
    best: ToolInfo | None = None
    for yt_name, program in JS_PROGRAMS:
        path, source, on_path = _locate(program, "", "js", which, isfile, platform, **kw)
        if not path:
            continue
        version = parse_js_version(_version_of(path, ["--version"], runner))
        info = ToolInfo(yt_name, path, version, source, on_path=on_path)
        if yt_name == "deno" and on_path:
            return info
        if best is None:
            best = info
    if best is None:
        return ToolInfo("deno", note="not found; Windows: winget install DenoLand.Deno")
    if best.name != "deno":
        best.note = f"only {best.name} was found; Utabako tells yt-dlp to use it (Deno is the recommended one)"
    return best


def ytdlp_js_runtimes(info: ToolInfo) -> dict | None:
    if not info.found or (info.name == "deno" and info.on_path):
        return None
    return {info.name: {"path": info.path}}


def version_key(text: str | None) -> tuple[int, ...]:
    nums = re.findall(r"\d+", (text or "").split("+")[0])
    return tuple(int(n) for n in nums[:3])


def is_newer(latest: str | None, installed: str | None) -> bool:
    return bool(version_key(latest)) and version_key(latest) > version_key(installed)


def latest_version(http=None) -> str | None:
    from app.core.http import HttpClient, HttpError

    client = http or HttpClient(retries=1, timeout=15)
    try:
        data = client.get_json("https://pypi.org/pypi/yt-dlp/json")
    except (HttpError, ImportError) as exc:
        log.warning("could not read the latest yt-dlp version: %s", exc)
        return None
    finally:
        if http is None:
            client.close()
    try:
        return str(data["info"]["version"])
    except (TypeError, KeyError):
        return None


def installed_version_fresh(runner=subprocess.run) -> str | None:
    try:
        proc = runner([sys.executable, "-c", "from yt_dlp.version import __version__ as v; print(v)"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return _first_line(proc.stdout) or None if proc.returncode == 0 else None


@dataclass
class ProbeResult:
    ok: bool
    seconds: float = 0.0
    kind: str = ""
    message: str = ""
    size: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


def parse_probe_failure(stderr: str) -> tuple[str, str]:
    m = re.search(r"error \[(\w+)\]: (.+)", stderr or "")
    if m:
        return m.group(1), re.sub(r"\s*\(can be retried\)$", "", m.group(2).strip())
    m = re.search(r"error: (.+)", stderr or "")
    return "", (m.group(1).strip() if m else _first_line(stderr) or "the probe failed without a message")


def probe_ytdlp(*, runner=subprocess.run, video_id: str = PROBE_VIDEO_ID, timeout: float = 180, ffmpeg: str | None = None,
                python: str | None = None, run_py: Path | None = None) -> ProbeResult:
    run_py = run_py or paths.PROJECT_ROOT / "run.py"
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="utabako-probe-") as tmp:
        cmd = [python or sys.executable, str(run_py), "download", video_id, "--out", tmp, "--format", "mp3", "--name", "probe", "--exists", "overwrite"]
        if ffmpeg:
            cmd += ["--ffmpeg", ffmpeg]
        try:
            proc = runner(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            return ProbeResult(False, time.monotonic() - started, "network", f"the probe did not finish in {timeout:.0f} s")
        except OSError as exc:
            return ProbeResult(False, time.monotonic() - started, "missing", f"could not start the probe: {exc}")
        took = time.monotonic() - started
        out = Path(tmp) / "probe.mp3"
        if proc.returncode == 0 and out.is_file() and out.stat().st_size > 0:
            return ProbeResult(True, took, size=out.stat().st_size)
        kind, message = parse_probe_failure(proc.stderr)
        return ProbeResult(False, took, kind, message)


@dataclass
class UpdateReport:
    before: str | None = None
    latest: str | None = None
    after: str | None = None
    action: str = "none"
    probe: ProbeResult | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.action in ("none", "available", "updated")

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ok"] = self.ok
        return d


def _pip(spec: str, runner) -> tuple[bool, str]:
    cmd = [sys.executable, "-m", "pip", "install", "-U", spec, "--disable-pip-version-check"]
    try:
        proc = runner(cmd, capture_output=True, text=True, timeout=600, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return False, "pip did not finish in 10 minutes"
    except OSError as exc:
        return False, f"could not start pip: {exc}"
    text = proc.stdout + "\n" + proc.stderr
    if proc.returncode != 0 and "externally-managed-environment" in text:
        return False, ("this Python is managed by the system (PEP 668), so pip refuses to change it. "
                       "Run Utabako from a virtual environment (python -m venv .venv) and update there.")
    tail = "\n".join(text.strip().splitlines()[-6:])
    return proc.returncode == 0, tail


def update_ytdlp(*, check_only: bool = False, force: bool = False, run_probe: bool = True, runner=subprocess.run,
                 installed: Callable[[], str | None] | None = None, latest: Callable[[], str | None] | None = None,
                 probe: Callable[[], ProbeResult] | None = None) -> UpdateReport:
    from app.core.download import ytdlp

    rep = UpdateReport()
    rep.before = (installed or ytdlp.ytdlp_version)()
    rep.latest = (latest or latest_version)()
    rep.after = rep.before
    if rep.latest is None:
        rep.notes.append("the newest version could not be read (offline?)")
    needs = force or rep.before is None or is_newer(rep.latest, rep.before)
    if not needs:
        rep.action = "none"
        return rep
    if check_only:
        rep.action = "available"
        return rep
    ok, tail = _pip(PIP_PACKAGE, runner)
    if not ok:
        rep.action, rep.after = "failed", rep.before
        rep.notes.append(f"pip failed: {tail}")
        return rep
    rep.after = installed_version_fresh(runner) or rep.latest
    rep.action = "updated"
    if not run_probe:
        return rep
    rep.probe = (probe or probe_ytdlp)()
    if rep.probe.ok:
        return rep
    rep.notes.append(f"probe failed [{rep.probe.kind or '?'}]: {rep.probe.message}")
    if rep.probe.kind in ENVIRONMENT_KINDS or not rep.before:
        rep.notes.append("kept the new version: the failure does not look like yt-dlp's fault" if rep.before else "no previous version to go back to")
        return rep
    ok, tail = _pip(f"{PIP_PACKAGE}=={rep.before}", runner)
    if ok:
        rep.action, rep.after = "rolled_back", rep.before
        rep.notes.append(f"went back to yt-dlp {rep.before}")
    else:
        rep.action = "failed"
        rep.notes.append(f"could not go back to {rep.before}: {tail}")
    return rep


def download_tools(settings, ffmpeg_arg: str | None = None) -> tuple[str | None, dict | None]:
    ffmpeg = find_ffmpeg(settings.ffmpeg_path)
    return ffmpeg_arg or ffmpeg.location, ytdlp_js_runtimes(find_js_runtime())
