<div align="center">

<img src="app/gui/assets/utabako-icon-256.png" width="120" alt="Utabako logo">

# Utabako 歌箱

**A song box for Vocaloid and Japanese music**<br>
Find it, download it, tag it and sing along.

<p>
  <img src=".github/badges/windows.svg" alt="Available for Windows">
  <a href="https://github.com/Displaysss/utabako-ios"><img src=".github/badges/iphone.svg" alt="Available for iPhone"></a>
  <img src=".github/badges/python.svg" alt="Python">
  <img src=".github/badges/qt.svg" alt="PySide6">
  <img src=".github/badges/ytdlp.svg" alt="yt-dlp">
  <br>
  <img src=".github/badges/ffmpeg.svg" alt="ffmpeg">
  <img src=".github/badges/vocadb.svg" alt="VocaDB">
  <img src=".github/badges/lrclib.svg" alt="LRCLIB">
</p>

[Features](#features) · [Install](#install) · [iPhone](#iphone) · [Shortcuts](#shortcuts) · [Build](#build) · [Credits](#credits)

<br>

<img src="docs/miniplayer.png" alt="The miniplayer in its pill, square and tall sizes, showing two songs">

<sub>The glass miniplayer in its three sizes. Cover art belongs to its artists: Lil Miner and Yoshida Yasei.</sub>

</div>

## Features

<table>
<tr>
<td width="50%" valign="top">
<h3>Find music</h3>
Search by song, artist or album, or paste a YouTube link. Discover brings recommendations, charts, moods and VocaDB lists, and can hide songs you already have.
</td>
<td width="50%" valign="top">
<h3>Download it properly</h3>
A queue saves MP3 or M4A files with tags and cover art filled in.
</td>
</tr>
<tr>
<td valign="top">
<h3>Sing along</h3>
Lyrics in Japanese, romaji and English where available, synced when a source has timing. You can also tap along to time them yourself.
</td>
<td valign="top">
<h3>Keep it close</h3>
A library with a player and tag editor, plus a miniplayer that stays on top with the current lyric and what's up next.
</td>
</tr>
</table>

Make it yours with dark and light themes, accent colour, panel opacity, corner radius and background pictures.

## Install


You need Windows, Python 3.12, ffmpeg and Deno (needed for YouTube).

```powershell
winget install ffmpeg
winget install DenoLand.Deno

git clone https://github.com/Displaysss/Utabako
cd Utabako
python -m pip install -r requirements.txt
python run.py gui
```

For automatic lyric sync (optional):

```powershell
python -m pip install -r requirements-sync.txt
```

## iPhone

[Utabako for iPhone](https://github.com/Displaysss/utabako-ios) can get songs from this PC, download new ones and time lyrics with its help.

1. Put both devices on the same home Wi-Fi.
2. On your PC, open **Settings**, turn on **Let my iPhone get and download songs over home Wi-Fi** and show a pairing code.
3. On your iPhone, open **Settings → Get songs from my PC** and enter the address and the 6-digit code.

The connection is plain HTTP, so don't pair on public Wi-Fi.

## Shortcuts

| Keys | Action |
|---|---|
| `Ctrl+1` to `Ctrl+5` | Search, Discover, Queue, Library, Settings |
| `Ctrl+Tab` | Next page |
| `Ctrl+M` | Open the miniplayer |
| `Esc` in the miniplayer | Back to the full window |

## Build

Build the Windows app with:

```powershell
powershell -ExecutionPolicy Bypass -File .\build_windows.ps1
```

The app is created in `dist\Utabako`. With [Inno Setup 6](https://jrsoftware.org/isinfo.php) installed, an installer is made too. The build includes automatic lyric sync, so it downloads torch and is large. The Whisper model is downloaded on first use, or from Settings.

## Status

In development. The packaged build and installer are still being tested.

## Credits

Lyrics and song data come from LRCLIB, VocaDB and the Vocaloid Lyrics Wiki. Built with PySide6, yt-dlp, ffmpeg, ytmusicapi, mutagen and pykakasi. Logos belong to their respective owners.

## Disclaimer

For personal use. Only download music you have the right to, follow the terms of the services you use, and support the artists.
