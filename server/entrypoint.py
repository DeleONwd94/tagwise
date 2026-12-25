"""Container start: picks the user Tagwise runs as, so nobody has to run chown by hand.

Order: PUID/PGID, then the owner of an existing database, then the owner of the music folder, then 1000:1000.
With `user:` set in Docker the container is not root and this only starts the app.
"""
import os
import sys
from pathlib import Path

DATA = Path(os.environ.get("TAGWISE_DATA") or "/data")


def roots() -> list[Path]:
    return [Path(p.strip()) for p in os.environ.get("TAGWISE_ROOTS", "").split(":") if p.strip()]


def owner(path: Path) -> tuple[int, int] | None:
    """Owner of an existing path; None when it is missing or belongs to root."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_uid, st.st_gid) if st.st_uid else None


def choose() -> tuple[int, int]:
    puid, pgid = os.environ.get("PUID", "").strip(), os.environ.get("PGID", "").strip()
    if puid or pgid:
        if not (puid.isdigit() and (pgid.isdigit() or not pgid)):
            sys.exit("Tagwise: PUID and PGID must be numbers (run `id -u` and `id -g` to see yours).")
        return int(puid), int(pgid or puid)
    for path in (DATA / "library.db", *roots()):
        found = owner(path)
        if found:
            return found
    return 1000, 1000


def give(path: Path, uid: int, gid: int) -> None:
    st = path.lstat()
    if (st.st_uid, st.st_gid) != (uid, gid):
        os.chown(path, uid, gid, follow_symlinks=False)


def main() -> None:
    if os.getuid() == 0:
        uid, gid = choose()
        try:
            DATA.mkdir(parents=True, exist_ok=True)
            give(DATA, uid, gid)
            for folder, dirs, files in os.walk(DATA):  # only Tagwise's own database and settings
                for name in dirs + files:
                    give(Path(folder) / name, uid, gid)
            for root in roots():  # a folder Docker has just created is empty and owned by root; music is never touched
                if root.is_dir() and not owner(root) and not any(root.iterdir()):
                    give(root, uid, gid)
        except OSError as e:
            print(f"Tagwise: could not change the owner of a folder ({e}).", flush=True)
        try:
            os.setgroups([])
            os.setgid(gid)
            os.setuid(uid)
        except PermissionError:
            sys.exit("Tagwise: this container may not switch users. Set `user: \"UID:GID\"` in the compose file, "
                     "or allow the SETUID, SETGID and CHOWN capabilities.")
        os.environ["HOME"] = str(DATA)
    print(f"Tagwise: running as {os.getuid()}:{os.getgid()}", flush=True)
    for root in roots():
        if not os.path.ismount(root):
            print(f"Tagwise: {root} is not mounted. Map your music folder to it, or files there are lost with the "
                  "container.", flush=True)
    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
