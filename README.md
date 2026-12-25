<p align="center"><img src="installer/tagwise.png" width="88" alt="Tagwise icon"></p>
<h1 align="center">Tagwise</h1>
<p align="center">Open-source music library organizer for Windows and Docker.<br>
Identifies your songs, fixes their tags and organizes your folders, always with your approval.</p>

<p align="center">
<a href="https://github.com/DeleONwd94/tagwise-releases/releases/latest"><img src="https://img.shields.io/github/v/release/DeleONwd94/tagwise-releases?label=version&color=2dd4bf" alt="Latest version"></a>
<a href="https://github.com/DeleONwd94/tagwise/actions/workflows/tests.yml"><img src="https://github.com/DeleONwd94/tagwise/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
<a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0-0f766e" alt="GPL-3.0"></a>
</p>

<p align="center"><b><a href="https://github.com/DeleONwd94/tagwise-releases/releases/latest/download/Tagwise-Setup.exe">Download for Windows</a> · <a href="#docker-nas-or-server">Install with Docker</a></b></p>

![Tagwise review list: current tags next to the suggested fixes, with the status of each song](docs/img/en/review.png)

Music collections end up with missing artists, inconsistent album names, repeated tracks and messy folders. Tagwise reads each file, compares it with online sources and shows what it would change. You review, adjust if you like, and only then organize.

**Your music is safe:** in **Copy** mode the original files are not changed, nothing is overwritten, and every organize run can be undone.

## Install

### Windows

1. [Download Tagwise-Setup.exe](https://github.com/DeleONwd94/tagwise-releases/releases/latest/download/Tagwise-Setup.exe) and run it. No administrator rights needed.
2. Choose one folder. Tagwise creates the rest.

> **"Windows protected your PC"?** The installer is not digitally signed yet. Click **More info**, then **Run anyway**.

Requires Windows 10 or 11. Tagwise tells you when there is a new version and asks before installing it.

### Docker (NAS or server)

Replace `/path/to/your/music` and run:

```bash
docker run -d --name tagwise --restart unless-stopped -p 8767:8767 \
  -v /path/to/your/music:/music -v tagwise-data:/data \
  ghcr.io/deleonwd94/tagwise:latest
```

Open `http://SERVER-IP:8767`, create your account, and choose one folder. There are no permissions to set up: Tagwise runs as the owner of your music folder.

Prefer Compose, TrueNAS, Synology or Unraid? See the [server guide](server/README.md).

## First run: one folder

Tagwise asks for a single main folder, then creates and configures everything inside it.

![First-run screen asking for one main folder, with the list of folders it will create](docs/img/en/setup.png)

| Folder | What it is for | Windows | Docker |
|---|---|:-:|:-:|
| `Inbox` | drop new music here | | ✓ |
| `Library` | your organized music | ✓ | ✓ |
| `_Review` | songs that need your decision | | ✓ |
| `_Discarded` | songs you discard while reviewing | ✓ | ✓ |
| `_Trash` | songs you delete, until you empty it | * | ✓ |

\* On a local Windows disk, deleted songs go to the Recycle Bin. `_Trash` is only created for network folders.

Already have a library? Point to it on the same screen. You can change any folder later in **Settings**.

## How it works

**1. Analyze.** Choose where your music is. This step only reads files.

![Home screen with the inbox folder already selected](docs/img/en/home.png)

**2. Review.** See what will change, edit, listen and compare with online results. The Albums screen shows which tracks are missing.

![Albums screen showing two missing tracks of an album](docs/img/en/albums.png)

**3. Organize.** Check the folder preview, then confirm.

![Preview of the new folders, by artist and album](docs/img/en/preview.png)

<sub>Screenshots use a demo library with fictional artists and songs.</sub>

## Features

| | |
|---|---|
| **Tag fixes** | Compares tags, file name and folder. Cleans titles, unifies album spellings and finds duplicates. |
| **Online search** | Deezer, iTunes and MusicBrainz, with no sign-up. Discogs, Last.fm and AcoustID are optional, with your own key. |
| **Sound check** | Compares your file with the official 30-second preview and warns you when the name matches but the sound does not. |
| **Quality check** | Flags low bitrate, FLAC files probably converted from MP3, fake high resolution and corrupted files. |
| **Covers and lyrics** | Finds both, with synced lyrics when available. |
| **Organizing** | Copies, moves or reorganizes in place, with preset or custom folder formats. |
| **Automatic inbox** (Docker) | Organizes what lands in `Inbox`. Songs it is not sure about go to `_Review`. |
| **Monthly library check** (Docker) | Reads the library once a month, organizes new songs it is sure about, fills in missing tags and lists the rest for you to approve. |
| **Wrong names found by sound** | Compares the songs with each other, offline: the same sound under two different names means one of them is wrong. |
| **Languages** | English, Spanish and Brazilian Portuguese. |

## Privacy

- Your music is never uploaded, and there is no telemetry.
- Searches send details such as artist, title and album to the online sources.
- AcoustID is optional. It sends an audio fingerprint, not the song.
- Keys and history stay on your computer or server.

## Known limitations

- Regional, unreleased or little-known music may not exist in the online sources.
- Not every song has a preview for the sound check, or lyrics.
- The desktop app is Windows only. On macOS and Linux, use Docker.

## More

- [How well it works on a real 27,000-song library](https://github.com/DeleONwd94/tagwise-releases/blob/main/docs/EFFICIENCY-REPORT.md)
- [Strengths, weaknesses and comparison with MusicBrainz Picard](https://github.com/DeleONwd94/tagwise-releases/blob/main/docs/STRENGTHS-AND-WEAKNESSES.md)
- [Using Tagwise with Aurral](https://github.com/DeleONwd94/tagwise-releases/blob/main/docs/USING-WITH-AURRAL.md)
- [Development and contributing](CONTRIBUTING.md)
- Found a problem? [Open an issue](https://github.com/DeleONwd94/tagwise/issues) with your Tagwise version and what happened. For security problems, see [SECURITY.md](SECURITY.md).

## License

[GPL-3.0](LICENSE) or later. The Windows installer also includes [Chromaprint](https://acoustid.org/chromaprint) (fpcalc, with FFmpeg) and the Python libraries in `requirements.txt`, each under its own license. [htmx](https://htmx.org) is in `mlo/static/`.

<sub>Deezer, iTunes, MusicBrainz, Discogs, Last.fm, AcoustID and LRCLIB belong to their respective owners. Tagwise is not affiliated with these services.</sub>
