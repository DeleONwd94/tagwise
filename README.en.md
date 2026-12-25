<p align="right"><a href="README.md">Português</a> · <b>English</b></p>
<p align="center"><img src="installer/tagwise.png" width="88" alt="Tagwise icon"></p>
<h1 align="center">Tagwise</h1>
<p align="center">Open-source music library organizer for Windows and Docker servers.<br>
Identifies your songs, fixes their information and organizes your folders, always with your approval.</p>

<p align="center">
<a href="https://github.com/DeleONwd94/tagwise-releases/releases/latest"><img src="https://img.shields.io/github/v/release/DeleONwd94/tagwise-releases?label=version&color=2dd4bf" alt="Latest version"></a>
<a href="https://github.com/DeleONwd94/tagwise/actions/workflows/tests.yml"><img src="https://github.com/DeleONwd94/tagwise/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
<a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0-0f766e" alt="GPL-3.0"></a>
</p>

<p align="center"><b><a href="https://github.com/DeleONwd94/tagwise-releases/releases/latest">Download the latest version</a> · <a href="server/README.en.md">Install with Docker</a></b></p>

![Tagwise review list: current information next to the suggested fixes, with cover and status for each song](docs/img/en/review.png)

## What it is

Music collections often have files without an artist, inconsistent album names, repeated tracks and messy folders. Tagwise analyzes each file, compares it with online sources and shows what it suggests changing. You review, adjust if you like, and only then organize.

In **Copy** mode, the original files are not changed. Every run can be undone.

## Features

| | |
|---|---|
| **Analysis** | Compares metadata, file name and folder. Cleans titles, unifies album spellings and finds duplicates. |
| **Online search** | Searches Deezer, iTunes and MusicBrainz without signing up. Discogs and Last.fm are optional, with your own key. |
| **Sound check** | Compares the audio in your file with the official 30-second preview. If the name matches but the sound does not, it only warns you. |
| **Albums** | Compares with the official track list and shows what is missing. |
| **Quality** | Flags low bitrate, FLAC files possibly converted from MP3, fake high resolution and corrupted files. |
| **Covers and lyrics** | Finds covers and lyrics, synced when available. |
| **Organizing** | Copies, moves or reorganizes in place, with a folder preview, preset or custom formats, and undo. |
| **Performance** | Reads several songs at once and slows down when the computer is busy. Works with network folders (NAS). |
| **Languages** | English, Spanish and Brazilian Portuguese. |

## How it works

### 1. Analyze
Choose the folders. This step is read-only.

![Home screen, where folders are chosen](docs/img/en/home.png)

### 2. Review
See what will change, edit, listen and compare with online results. You can also check which tracks are missing from each album.

![Albums screen, showing missing tracks](docs/img/albuns.png)

### 3. Organize
Check the folder preview before confirming.

![Preview of folders organized by artist and album](docs/img/en/preview.png)

<sub>Screenshots show a demo library with fictional artists and songs. The albums screen is in Portuguese.</sub>

## Installation

### Windows

1. Open the [latest version page](https://github.com/DeleONwd94/tagwise-releases/releases/latest) and download `Tagwise-Setup-x.y.z.exe`.
2. Run the installer. Administrator rights are not required.
3. Open **Tagwise** from the Start Menu or the Desktop.

> **"Windows protected your PC"?** The installer is not digitally signed yet. Click **More info**, then **Run anyway**.

**Language:** Tagwise follows the Windows language. You can change it in **Settings → Language**.

**Updates:** when opened, Tagwise checks for a new version and asks before installing.

**Requirements:** Windows 10 or 11. Internet access for online searches.

### Docker (NAS or server)

The same interface in your browser, with an account and password, plus a watched folder that organizes itself. Image: `ghcr.io/deleonwd94/tagwise` (amd64 and arm64).

1. Download [server/compose.yaml](server/compose.yaml), then set your folders and `user` (the owner of the music files).
2. Create the data folder with the same owner: `mkdir data && chown 1000:1000 data`.
3. Run `docker compose up -d` and open `http://SERVER-IP:8767` from your local network.
4. Create the account right away and save the recovery code, which is shown only once.

Use it on your local network or through a VPN; avoid exposing it to the internet. See the full [server guide](server/README.en.md).

## Privacy

- Your songs are not uploaded. The comparison with the preview happens on your computer.
- Searches send information such as artist, title and album to the sources.
- AcoustID recognition is optional and sends the audio fingerprint, not the song.
- Access keys and history are stored only on your computer.

## Real-world efficiency

The [efficiency report](docs/RELATORIO_EFICIENCIA.md) (in Portuguese) covers 13 days of use on a 27,000-song library on a NAS. For features, weaknesses and a comparison with Picard, see the [fact sheet](https://github.com/DeleONwd94/tagwise-releases/blob/main/docs/TAGWISE-FOR-AI-AGENTS.md).

## Development

Python 3.12, FastAPI, HTMX and SQLite, in its own window with pywebview. `run.bat` sets up the environment and opens the app in the browser.

```
.venv\Scripts\python -m pytest -q      # tests
.venv\Scripts\python tagwise.py        # opens in its own window
build.bat                              # creates dist\Tagwise-Setup-<version>.exe
```

To recognize songs by sound, download [fpcalc (Chromaprint)](https://acoustid.org/chromaprint) and put `fpcalc.exe` in `tools\`. The sound tests and `build.bat` need it; `build.bat` also uses [Inno Setup 6](https://jrsoftware.org/isinfo.php).

The code is in `mlo/`: `web.py` (interface), `jobs.py` (background tasks), `analyze.py` and `online.py` (proposals and searches), `organize.py` (organize and undo), `auto.py` (watched folder), `auth.py` and `account.py` (server login). Comments are in Portuguese. Want to help? See [CONTRIBUTING.md](CONTRIBUTING.md).

## Known limitations

- Regional, unreleased or little-known music may not exist in the online sources.
- Not every song has a preview for the sound check, or lyrics available.
- Release notes are mostly in Portuguese.

## Problems and suggestions

Open an [issue](https://github.com/DeleONwd94/tagwise/issues) with your Tagwise version and what happened. Security problems: see [SECURITY.md](SECURITY.md).

## License

[GPL-3.0](LICENSE) or later. You may use, study, change and redistribute it; modified versions you distribute must keep the same license and stay open. Outside this repository, the installer includes [Chromaprint](https://acoustid.org/chromaprint) (fpcalc, with FFmpeg) and the Python libraries in `requirements.txt`, each under its own license; [htmx](https://htmx.org) is in `mlo/static/`.

<sub>Deezer, iTunes, MusicBrainz, Discogs, Last.fm, AcoustID and LRCLIB belong to their respective owners. Tagwise is not affiliated with these services.</sub>
