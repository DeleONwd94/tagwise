"""Baixa a capa do álbum e grava dentro do arquivo de música (só na cópia/destino)."""
from functools import lru_cache
from pathlib import Path

import httpx
import mutagen
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3
from mutagen.mp4 import MP4, MP4Cover


FOLDER_NAMES = ("cover", "folder", "front", "capa", "cd_cover", "cdcover", "albumart", "album", "frente")
IMAGES = (".jpg", ".jpeg", ".png")


def folder_image(d: Path, names=None) -> Path | None:
    """Imagem da pasta que serve de capa: com nome de capa, ou a única que existe. Não adivinha entre várias."""
    if names is None:
        try:
            names = [p.name for p in Path(d).iterdir() if p.is_file()]
        except OSError:
            return None
    imgs = sorted(n for n in names if n.lower().endswith(IMAGES) and not n.startswith("._"))
    by_stem = {n.rsplit(".", 1)[0].lower(): n for n in reversed(imgs)}
    for s in FOLDER_NAMES:
        if s in by_stem:
            return Path(d) / by_stem[s]
    return Path(d) / imgs[0] if len(imgs) == 1 else None


def embedded(path: Path) -> bytes | None:
    """A capa que está dentro do arquivo (a da frente, se houver)."""
    try:
        audio = mutagen.File(str(path))
        if isinstance(audio, FLAC):
            pics = audio.pictures
        elif isinstance(audio, MP4):
            v = (audio.tags or {}).get("covr")
            return bytes(v[0]) if v else None
        elif isinstance(getattr(audio, "tags", None), ID3):
            pics = audio.tags.getall("APIC")
        else:
            return None
        pic = next((p for p in pics if p.type == 3), pics[0] if pics else None)
        return pic.data if pic else None
    except Exception:
        return None


@lru_cache(maxsize=64)  # músicas do mesmo álbum baixam a capa uma vez só
def fetch(url: str) -> bytes:
    if url.startswith("file:"):  # imagem da pasta da música
        data = Path(url[5:]).read_bytes()
        if data[:3] != b"\xff\xd8\xff" and data[:4] != b"\x89PNG":
            raise ValueError("não é imagem")
        return data
    r = httpx.get(url, timeout=15, follow_redirects=True, headers={"User-Agent": "Tagwise (local app)"})
    r.raise_for_status()
    if not r.headers.get("content-type", "image/jpeg").startswith("image/"):
        raise ValueError("não é imagem")
    return r.content


def _mime(data: bytes) -> str:
    return "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"


def embed(path: Path, url: str) -> str | None:
    """Grava a capa se o arquivo ainda não tiver uma. Devolve aviso ou None."""
    try:
        audio = mutagen.File(str(path))
        if audio is None:
            return None
        if isinstance(audio, FLAC):
            if audio.pictures:
                return None
            data = fetch(url)
            pic = Picture()
            pic.type, pic.mime, pic.desc, pic.data = 3, _mime(data), "Capa", data
            audio.add_picture(pic)
        elif isinstance(audio, MP4):
            if audio.tags and audio.tags.get("covr"):
                return None
            data = fetch(url)
            fmt = MP4Cover.FORMAT_PNG if _mime(data) == "image/png" else MP4Cover.FORMAT_JPEG
            if audio.tags is None:
                audio.add_tags()
            audio.tags["covr"] = [MP4Cover(data, imageformat=fmt)]
        elif isinstance(getattr(audio, "tags", None), ID3) or audio.tags is None:
            # MP3, WAV, AIFF: tags ID3
            if audio.tags is None:
                try:
                    audio.add_tags()
                except Exception:
                    return None
            if not isinstance(audio.tags, ID3):
                return None
            if audio.tags.getall("APIC"):
                return None
            data = fetch(url)
            audio.tags.add(APIC(encoding=3, mime=_mime(data), type=3, desc="Capa", data=data))
        else:
            return None  # OGG/WMA etc.: sem capa por enquanto
        audio.save()
        return None
    except Exception as e:
        return f"capa não gravada ({type(e).__name__})"


def remove(path: Path) -> None:
    """Tira as capas de dentro do arquivo (só no Desfazer, quando ele não tinha capa antes)."""
    audio = mutagen.File(str(path))
    if isinstance(audio, FLAC):
        audio.clear_pictures()
    elif isinstance(audio, MP4) and audio.tags:
        audio.tags.pop("covr", None)
    elif isinstance(getattr(audio, "tags", None), ID3):
        audio.tags.delall("APIC")
    else:
        return
    audio.save()


@lru_cache(maxsize=256)
def other_cover(artist: str | None, album: str | None, title: str | None) -> str | None:
    """Outra fonte de capa, quando o link salvo não existe mais."""
    return find_cover(artist, album, title)


def has_embedded(path: Path) -> bool:
    """O arquivo já tem capa dentro dele?"""
    try:
        audio = mutagen.File(str(path))
        if audio is None:
            return False
        if isinstance(audio, FLAC):
            return bool(audio.pictures)
        if isinstance(audio, MP4):
            return bool(audio.tags and audio.tags.get("covr"))
        tags = getattr(audio, "tags", None)
        if isinstance(tags, ID3):
            return bool(tags.getall("APIC"))
        return bool(tags and any(k.lower().startswith(("metadata_block_picture", "covr")) for k in tags.keys()))
    except Exception:
        return False


def find_cover(artist: str | None, album: str | None, title: str | None = None) -> str | None:
    """Procura a capa: álbum no Deezer → álbum no iTunes → música no Deezer (singles)."""
    from mlo import online
    from mlo.analyze import key, primary_artist
    a = primary_artist(artist) or artist or ""
    ka = key(a)

    def ok(name):  # o artista do resultado precisa bater
        kn = key(name or "")
        return bool(ka and kn) and (ka in kn or kn in ka)

    def same(name):  # e o álbum também: outro disco do mesmo artista não serve
        return online.same_album(album, name)

    def safe(fn):
        try:
            return fn()
        except Exception:
            return None

    if album:
        q = f"{a} {album}".strip()
        r = safe(lambda: online.deezer_get("search/album", {"q": q, "limit": 5}))
        for it in (r or {}).get("data", []):
            if ok((it.get("artist") or {}).get("name")) and same(it.get("title")) and it.get("cover_xl"):
                return it["cover_xl"]
        r = safe(lambda: online.itunes_get("search", {"term": q, "entity": "album", "limit": 5, "country": online.COUNTRY}))
        for it in (r or {}).get("results", []):
            if ok(it.get("artistName")) and same(it.get("collectionName")) and it.get("artworkUrl100"):
                return it["artworkUrl100"].replace("100x100", "600x600")
        if "discogs" in online.active_sources():  # só com a chave do próprio usuário
            r = safe(lambda: online._discogs_get("database/search", {
                "artist": a, "release_title": album, "type": "release", "per_page": 5}))
            for it in (r or {}).get("results", []):
                name = (it.get("title") or "").split(" - ", 1)[-1]  # "Artista - Álbum"
                if same(name) and it.get("cover_image") and not it["cover_image"].endswith("spacer.gif"):
                    return it["cover_image"]
    if title:
        r = safe(lambda: online.deezer_get("search", {"q": f"{a} {title}", "limit": 5}))
        for it in (r or {}).get("data", []):
            alb = it.get("album") or {}
            if online._same(it | {"artist": (it.get("artist") or {}).get("name")},
                            {"artist": a, "title": title}) and alb.get("cover_xl"):
                return alb["cover_xl"]
    return None
