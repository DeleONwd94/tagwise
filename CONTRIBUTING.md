# Contributing

## Report a problem or suggest something

Open an [issue](https://github.com/DeleONwd94/tagwise/issues) with your Tagwise version and the steps to reproduce. Remove passwords, keys and personal paths from logs and screenshots first.

## Change the code

1. Fork the repository and create a branch.
2. Add a test for your change and run `python -m pytest -q`.
3. Open a pull request.

One rule never changes: Tagwise never deletes or overwrites music on its own, and every organize run can be undone.

### Set up

Python 3.12, FastAPI, HTMX and SQLite, in its own window through pywebview. On Windows, `run.bat` prepares the environment and opens the app in the browser.

```
.venv\Scripts\python -m pytest -q      # tests
.venv\Scripts\python tagwise.py        # opens in its own window
build.bat                              # creates dist\Tagwise-Setup-<version>.exe
```

To identify songs by sound, download [fpcalc (Chromaprint)](https://acoustid.org/chromaprint) and put `fpcalc.exe` in `tools\`. The sound tests and `build.bat` need it. `build.bat` also uses [Inno Setup 6](https://jrsoftware.org/isinfo.php). App data is stored in `%LOCALAPPDATA%\Tagwise`.

### Modules

| Module | What it does |
|---|---|
| `mlo/scanner.py`, `mlo/tags.py` | Read files and tags |
| `mlo/analyze.py` | Local comparison and suggested fixes |
| `mlo/online.py`, `mlo/mb.py` | Online search and lyrics |
| `mlo/sound.py`, `mlo/fingerprint.py` | Fingerprints and sound check |
| `mlo/quality.py` | Audio quality |
| `mlo/albums.py`, `mlo/covers.py` | Albums and covers |
| `mlo/organize.py` | Organize and undo |
| `mlo/quicksetup.py` | First run: one folder, everything else created |
| `mlo/auto.py` | Automatic organizing of the inbox (server) |
| `mlo/jobs.py`, `mlo/perf.py` | Background tasks and parallel work |
| `mlo/auth.py`, `mlo/account.py` | Account and access (server) |
| `mlo/web.py`, `mlo/desktop.py` | Interface and app window |
| `server/entrypoint.py` | Picks the user the container runs as |

### Language of the code

Code comments and the source text of the interface are in Brazilian Portuguese. Translations are in `mlo/locales/strings.tsv` (columns: Portuguese, English, Spanish), and a test fails if one is missing. Issues, pull requests and documentation are in English.

Contributions are accepted under the project license, GPL-3.0-or-later.
