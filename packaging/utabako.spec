import importlib.util
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

root = Path(SPECPATH).parent
datas = [(str(root / "app/gui/assets"), "app/gui/assets"), (str(root / "app/gui/theme/template.qss"), "app/gui/theme")]
binaries, hidden = [], collect_submodules("app")
for package in ("yt_dlp", "yt_dlp_ejs", "ytmusicapi", "pykakasi",
                "stable_whisper", "whisper", "tiktoken", "tiktoken_ext", "torchaudio"):
    d, b, h = collect_all(package)
    datas, binaries, hidden = datas + d, binaries + b, hidden + h
datas.append((str(Path(importlib.util.find_spec("yt_dlp").origin).with_name("version.py")), "yt_dlp"))

a = Analysis([str(root / "launcher.py")], pathex=[str(root)], datas=datas, binaries=binaries, hiddenimports=hidden)
pyz = PYZ(a.pure)
icon = str(root / "app/gui/assets/utabako.ico")
window = EXE(pyz, a.scripts, exclude_binaries=True, name="utabako", console=False, icon=icon)
helper = EXE(pyz, a.scripts, exclude_binaries=True, name="utabako-helper", console=True, icon=icon)
COLLECT(window, helper, a.binaries, a.datas, name="Utabako")
