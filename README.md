<p align="center">
  <img src="app/gui/assets/utabako-icon-256.png" width="128" alt="Utabako logo">
</p>

# Utabako 歌箱

![Available for Windows](.github/badges/windows.svg)
![Python](.github/badges/python.svg)
![PySide6](.github/badges/qt.svg)
![yt-dlp](.github/badges/ytdlp.svg)
![ffmpeg](.github/badges/ffmpeg.svg)
![VocaDB](.github/badges/vocadb.svg)
![LRCLIB](.github/badges/lrclib.svg)

A desktop app for downloading and organising Vocaloid and Japanese music.

## Features

- Search by song name or paste a YouTube link
- Discover songs through recommendations, charts and VocaDB lists
- Download queue with MP3 and M4A support
- Automatic tags and cover art
- Lyrics in Japanese, romaji and English where available, synced when a source has timing
- Manual lyrics timing by tapping along
- Library with a built-in player and tag editing
- Dark and light themes with customisation
- Mini mode and tray notifications

## Requirements

- Windows
- Python 3.12
- [ffmpeg](https://ffmpeg.org/) (`winget install ffmpeg`)
- [Deno](https://deno.com/), needed for YouTube (`winget install DenoLand.Deno`)

## Run from source

    python -m pip install -r requirements.txt
    python -m pip install -r requirements-sync.txt   # optional: automatic lyric sync
    python run.py gui

## Build the Windows app

    powershell -ExecutionPolicy Bypass -File .\build_windows.ps1

The build includes automatic lyric sync, so it downloads torch and the app folder is
large. The Whisper model itself is downloaded on first use, or from Settings.

The app is created in `dist\Utabako`. With
[Inno Setup 6](https://jrsoftware.org/isinfo.php) installed, an installer is made too.

## Status

In development. The packaged build and installer are still being tested.

## Credits

Lyrics and song data come from LRCLIB, VocaDB and the Vocaloid Lyrics Wiki.
Built with PySide6, yt-dlp, ffmpeg, ytmusicapi, mutagen and pykakasi.
Logos belong to their respective owners.

## Disclaimer

For personal use. Only download music you have the right to, follow the
terms of the services you use, and support the artists.
