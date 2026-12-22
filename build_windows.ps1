Set-Location $PSScriptRoot
function Check($what) { if ($LASTEXITCODE -ne 0) { Write-Host "FAILED: $what"; exit 1 } }

$ffmpeg = (Get-Command ffmpeg.exe -ErrorAction SilentlyContinue).Source
$ffprobe = (Get-Command ffprobe.exe -ErrorAction SilentlyContinue).Source
if (-not $ffmpeg -or -not $ffprobe) { Write-Host "FAILED: ffmpeg and ffprobe must be on PATH"; exit 1 }

python -m pip install -r requirements.txt -r requirements-sync.txt pyinstaller; Check "installing requirements"
python -m PyInstaller packaging\utabako.spec --noconfirm; Check "PyInstaller"

New-Item -ItemType Directory -Force dist\Utabako\tools | Out-Null
Copy-Item $ffmpeg, $ffprobe dist\Utabako\tools

.\dist\Utabako\utabako-helper.exe doctor; Check "doctor"
.\dist\Utabako\utabako-helper.exe gui --smoke; Check "window smoke test"
.\dist\Utabako\utabako-helper.exe sync probe; Check "auto-sync (torch / stable-ts did not load)"
if (-not (Test-Path dist\Utabako\_internal\whisper\assets\mel_filters.npz)) { Write-Host "FAILED: Whisper data files are missing"; exit 1 }
Write-Host "Done: dist\Utabako\utabako.exe"

$iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($iscc) {
  $version = python -c "import app; print(app.__version__)"
  & $iscc "/DVersion=$version" packaging\installer.iss; Check "installer"
} else { Write-Host "No installer made: Inno Setup 6 is not installed (winget install JRSoftware.InnoSetup)" }
