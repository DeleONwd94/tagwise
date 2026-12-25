<p align="right"><a href="README.md">Português</a> · <b>English</b></p>

# Tagwise Server (Docker)

The same Tagwise in a container: open it in your browser (computer or phone), with an account and password. It can also organize a watched folder by itself.

## Install

1. Download [compose.yaml](compose.yaml), then set your folders and `user` (the owner of the music files; `id -u` and `id -g` show the numbers).
2. Create the data folder with the same owner: `mkdir data && chown 1000:1000 data`.
3. Run `docker compose up -d`. On TrueNAS: **Apps → Discover Apps → Custom App → Install via YAML**, with full paths in `volumes`.
4. From your local network, open `http://SERVER-IP:8767`, create the account and save the **recovery code**, which is shown only once.

To build the image from source, run this in the repository root: `docker build -t tagwise -f server/Dockerfile .`

## Variables

| Variable | What it does |
|---|---|
| `TAGWISE_ROOTS` | folders the app can use, separated by `:` |
| `TAGWISE_HOSTS` | accepted addresses, separated by commas (e.g. `192.168.1.50:8767,tagwise.example.com`); empty accepts any |
| `TAGWISE_COUNTRY` | country of the iTunes store used in searches, 2 letters (e.g. `US`, `GB`); default `BR` |
| `TAGWISE_DATA` | data folder (database, settings); default `/data` |
| `TAGWISE_PASSWORD` | only when upgrading from 1.2.0: the old panel password, used to create the account |
| `TAGWISE_SERVER=1` | turns on server mode (already set in the image) |

## Automatic organizing

In **Settings → Automatic organizing**, choose the watched folder and the library. Songs that Tagwise identifies with certainty go to the library; the rest go to `_Revisar` (to review).

If the watched folder is inside another app's folder, mount the parent folder: some apps delete empty subfolders, and a volume mounted directly on one would stop working. See also [Using Tagwise with Aurral](https://github.com/DeleONwd94/tagwise-releases/blob/main/docs/USING-WITH-AURRAL.md).

## Security

- Use it on your local network or through a VPN (WireGuard, Tailscale). The panel moves and rewrites files, so avoid exposing it to the internet.
- **Create the account right after installing.** Until it exists, anyone on the local network can create it. Behind a proxy or Docker, outside access may look local.
- 5 wrong passwords from one IP in 5 minutes block that IP for 5 minutes; 20 in total block login for everyone for 5 minutes. `X-Forwarded-For` is ignored because it can be forged: behind a proxy, the counted IP is the proxy's.

## Account

- **Profile** (Settings → Profile): change name, user and password, create a new recovery code, and sign out other devices.
- **Forgot password:** on the login page, use your user and recovery code. Each code works once and creates a new one.
- **Last resort:** delete `account.json` from the data folder and create the account again.
- **Unreadable `account.json`:** the server answers 503 to everything until you fix or delete the file; it never recreates the account by itself.
