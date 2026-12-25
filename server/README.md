# Tagwise Server (Docker)

Tagwise in a container: open it in the browser of any computer or phone, with your own account. It can also organize new music by itself.

## Install

You only need the path of your music folder.

### Docker Compose

1. Save [compose.yaml](compose.yaml) in an empty folder.
2. Replace `/path/to/your/music` with your folder. Keep the `:/music` at the end.
3. Run `docker compose up -d`.

### Docker command

```bash
docker run -d --name tagwise --restart unless-stopped -p 8767:8767 \
  -v /path/to/your/music:/music -v tagwise-data:/data \
  ghcr.io/deleonwd94/tagwise:latest
```

### TrueNAS, Synology, Unraid and Portainer

| System | Where |
|---|---|
| TrueNAS | **Apps → Discover Apps → Custom App → Install via YAML** |
| Synology | **Container Manager → Project → Create** |
| Unraid | the **Docker Compose Manager** plugin |
| Portainer | **Stacks → Add stack** |

Paste [compose.yaml](compose.yaml) and use **full paths** for both folders. Example: `/mnt/tank/apps/tagwise:/data` instead of `./tagwise-data:/data`.

## First run

1. Open `http://SERVER-IP:8767` and create your account.
2. Save the **recovery code**. It is shown only once.
3. Confirm the main folder. Tagwise creates `Inbox`, `Library`, `_Review`, `_Discarded` and `_Trash` in it and configures them.
4. Drop music in `Inbox`, or choose any other folder inside `/music`, and click **Analyze**.

![First-run screen asking for one main folder](../docs/img/en/setup.png)

**Already have a library?** Map the folder *above* it to `/music`. Then open **I already have an organized library** on this screen and choose it.

**Music all over the main folder?** That works too: analyze `/music` itself. `Library` is skipped because it is already organized.

To see this screen again, open **Settings → Set up all folders at once**.

## Automatic organizing

Tick **Organize new music in the inbox automatically** on the first run, or turn it on later in **Settings → Automatic organizing**. Every 10 minutes, Tagwise moves the songs it identifies with certainty from `Inbox` to `Library`. The rest go to `_Review`. You can undo any run.

If another app downloads into your inbox, keep `_Review` and `Library` outside that app's folder, because some apps delete files they did not create. See [Using Tagwise with Aurral](https://github.com/DeleONwd94/tagwise-releases/blob/main/docs/USING-WITH-AURRAL.md).

## Monthly library check

Turn it on in **Automatic → Library check**. Pick a day and an hour; the first check runs at the next chosen hour. You can also start one by hand.

- **New songs:** the ones Tagwise is sure about are organized.
- **Older songs:** only empty tags are filled in. Renaming, moving or discarding waits for your approval in the report.
- **Nothing is deleted.** Discarded copies go to `_Discarded`, and every change can be undone.
- **Two modes:** only what is new or changed, or read everything again (several hours on a large library).

If the container restarts, the check continues from the step it was on. Allow about 1.5 GB of memory for a library of 15,000 songs.

## Troubleshooting

| Problem | What to do |
|---|---|
| **"Tagwise cannot write to..."** | Run `ls -ln /path/to/your/music` on the server and set `PUID` and `PGID` to the two numbers shown for your files. Then run `docker compose up -d` again. |
| **My folder is not in the list** | Tagwise only sees what is mapped to `/music`. Check the left side of that line in the compose file. |
| **The page does not open** | Check that the container is running with `docker logs tagwise`, and that port 8767 is free. |
| **Forgot the password** | Use your user and recovery code on the login page. Without the code, delete `account.json` from the data folder and create the account again. |

## Update

Run `docker compose pull && docker compose up -d`. Your settings stay in the data folder.

Installations from before 1.2.0.9 keep working with no changes, including `user:` and separate library and inbox volumes.

## Variables

All are optional.

| Variable | What it does |
|---|---|
| `PUID`, `PGID` | user and group Tagwise runs as. Default: the owner of your music folder, or `1000` if that is root |
| `TZ` | time zone, such as `Europe/London` |
| `TAGWISE_COUNTRY` | iTunes store used in searches, 2 letters (`US`, `GB`...). Default: `BR` |
| `TAGWISE_ROOTS` | folders Tagwise may use, separated by `:`. Default: `/music` |
| `TAGWISE_HOSTS` | accepted addresses, separated by commas (`192.168.1.50:8767,tagwise.example.com`). Empty accepts any |
| `TAGWISE_DATA` | data folder. Default: `/data` |
| `TAGWISE_PASSWORD` | only when upgrading from 1.2.0: the old panel password, used to create the account |

## Security

- Use it on your local network or through a VPN (WireGuard, Tailscale). Tagwise moves and rewrites files, so do not expose it to the internet.
- **Create the account right after installing.** Until then, anyone on the local network can create it. Behind a proxy, outside access may look local.
- The container starts as root only to pick the right user, then drops to it. Set `user: "UID:GID"` to never start as root. The folders must then already belong to that user.
- Five wrong passwords from one address in 5 minutes block it for 5 minutes; 20 in total block login for everyone for 5 minutes. Behind a proxy, the counted address is the proxy's.
- If `account.json` is unreadable, the server answers 503 until you fix or delete it. It never recreates the account by itself.

## Build from source

In the repository root: `docker build -t tagwise -f server/Dockerfile .`
