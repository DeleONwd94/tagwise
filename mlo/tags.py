"""Leitura (somente leitura) de tags de arquivos de áudio."""
import re
from dataclasses import dataclass, field
from pathlib import Path

import mutagen
from mutagen.apev2 import APENoHeaderError, APEv2
from mutagen.easymp4 import EasyMP4Tags
from mutagen.id3 import ID3
from mutagen.mp4 import MP4Tags

TAG_KEYS = ("title", "artist", "album", "albumartist", "date", "tracknumber", "discnumber", "genre")
# tags extras (como no Picard): lidas, propostas e gravadas, mas fora da comparação principal
EXTRA_KEYS = ("tracktotal", "disctotal", "isrc", "label", "releasetype", "barcode", "composer")
EXTRA_PT = {"tracktotal": "Total de faixas", "disctotal": "Total de discos", "isrc": "ISRC",
            "label": "Gravadora", "releasetype": "Tipo de lançamento", "barcode": "Código de barras",
            "composer": "Compositor"}
# nome da tag extra em cada formato (ID3 "easy" / Vorbis-FLAC / MP4 "easy")
EXTRA_ID3 = {"isrc": "isrc", "label": "organization", "releasetype": "musicbrainz_albumtype",
             "barcode": "barcode", "composer": "composer"}
EXTRA_VORBIS = {"tracktotal": ("tracktotal", "totaltracks"), "disctotal": ("disctotal", "totaldiscs"),
                "isrc": ("isrc",), "label": ("label", "organization", "publisher"),
                "releasetype": ("releasetype", "musicbrainz_albumtype"), "barcode": ("barcode", "upc"),
                "composer": ("composer",)}
ID3_EXTRA_FRAMES = {"isrc": "TSRC", "label": "TPUB", "composer": "TCOM"}

# IDs do MusicBrainz/AcoustID (gravados pelo Picard): com eles, 1 pedido por álbum basta
MBID_KEYS = ("mb_recording", "mb_release", "mb_releasegroup", "mb_artist", "acoustid")
# nome em FLAC/Vorbis, que é também o nome "easy" do MP3 e do M4A
MBID_NAMES = {"mb_recording": "musicbrainz_trackid", "mb_release": "musicbrainz_albumid",
              "mb_releasegroup": "musicbrainz_releasegroupid", "mb_artist": "musicbrainz_artistid",
              "acoustid": "acoustid_id"}
# descrição no TXXX do ID3 e no campo livre do M4A (a gravação no ID3 fica no UFID)
MBID_DESC = {"mb_recording": "MusicBrainz Track Id", "mb_release": "MusicBrainz Album Id",
             "mb_releasegroup": "MusicBrainz Release Group Id", "mb_artist": "MusicBrainz Artist Id",
             "acoustid": "Acoustid Id"}
MB_UFID = "UFID:http://musicbrainz.org"
MP4_FREEFORM = "----:com.apple.iTunes:"
for _k in ("mb_releasegroup", "acoustid"):  # o M4A "easy" do Mutagen não conhece estes dois
    if MBID_NAMES[_k] not in EasyMP4Tags.Get:
        EasyMP4Tags.RegisterFreeformKey(MBID_NAMES[_k], MBID_DESC[_k])

ID3_FRAMES = {"title": "TIT2", "artist": "TPE1", "album": "TALB", "albumartist": "TPE2",
              "date": "TDRC", "tracknumber": "TRCK", "discnumber": "TPOS", "genre": "TCON"}

ASF_KEYS = {"title": "Title", "artist": "Author", "album": "WM/AlbumTitle",
            "albumartist": "WM/AlbumArtist", "date": "WM/Year", "tracknumber": "WM/TrackNumber",
            "discnumber": "WM/PartOfSet", "genre": "WM/Genre"}


@dataclass
class TagResult:
    tags: dict = field(default_factory=lambda: dict.fromkeys(TAG_KEYS))
    duration: float | None = None
    error: str | None = None
    extras: dict = field(default_factory=lambda: dict.fromkeys(EXTRA_KEYS + MBID_KEYS))
    info: dict = field(default_factory=dict)  # bitrate (kbps), samplerate, bits, channels


def _first(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
        if value is None:
            return None
    text = getattr(value, "text", None)
    if text is not None:
        return _first(text)
    value = getattr(value, "value", value)
    s = str(value).strip()
    return s or None


def _get(tags, key: str):
    if isinstance(tags, ID3):
        frame = tags.get(ID3_FRAMES[key])
        return frame.text if frame else None
    for k in (key, ASF_KEYS[key]):
        try:
            if k in tags:
                return tags[k]
        except (KeyError, ValueError, TypeError):
            pass
    return None


def year_of(s: str | None) -> str | None:
    m = re.search(r"(19|20)\d{2}", str(s or ""))
    return m.group(0) if m else None


WV_APE = {"title": "Title", "artist": "Artist", "album": "Album", "albumartist": "Album Artist",
          "date": "Year", "tracknumber": "Track", "discnumber": "Disc", "genre": "Genre"}


def wavpack_info(path: Path) -> dict | None:
    """Cabeçalho de WavPack com taxa fora da tabela padrão (ex.: 176,4 kHz), que o Mutagen não lê."""
    with open(path, "rb") as f:
        d = f.read(262144)
    if d[:4] != b"wvpk" or len(d) < 32:
        return None
    size, total, flags = (int.from_bytes(d[a:a + 4], "little") for a in (4, 12, 24))
    rate, pos, end = None, 32, min(len(d), size + 8)
    while pos + 4 <= end:
        mid, n, head = d[pos], d[pos + 1], 2
        if mid & 0x80:
            n, head = n | d[pos + 2] << 8 | d[pos + 3] << 16, 4
        if mid & 0x3F == 0x27:
            rate = int.from_bytes(d[pos + head:pos + head + n * 2 - (1 if mid & 0x40 else 0)], "little")
            break
        pos += head + n * 2
    if not rate:
        return None
    length = total / rate if total != 0xFFFFFFFF else None
    return {"length": length, "samplerate": rate, "bits": ((flags & 3) + 1) * 8, "channels": 1 if flags & 4 else 2,
            "bitrate": round(Path(path).stat().st_size * 8 / length / 1000) if length else None}


def _read_wavpack(path: Path) -> TagResult | None:
    try:
        info = wavpack_info(path)
        if not info:
            return None
        r = TagResult(duration=info["length"],
                      info={k: info[k] for k in ("bitrate", "samplerate", "bits", "channels")})
        try:
            ape = APEv2(str(path))
            for k, n in WV_APE.items():
                if n in ape:
                    r.tags[k] = str(ape[n]).split("\x00")[0].strip() or None
            r.extras = read_extras({}, r.tags)
        except APENoHeaderError:
            pass
        return r
    except Exception:
        return None


def read_tags(path: Path) -> TagResult:
    result = TagResult()
    try:
        audio = mutagen.File(str(path), easy=True)
    except Exception as e:  # mutagen lança vários tipos para arquivos inválidos
        if Path(path).suffix.lower() == ".wv":
            wv = _read_wavpack(Path(path))
            if wv:
                return wv
        result.error = f"{type(e).__name__}: {e}"
        return result
    if audio is None:
        result.error = "Formato não reconhecido"
        return result
    length = getattr(getattr(audio, "info", None), "length", None)
    result.duration = float(length) if length else None
    info = getattr(audio, "info", None)
    br = getattr(info, "bitrate", None)
    result.info = {"bitrate": round(br / 1000) if br else None,
                   "samplerate": getattr(info, "sample_rate", None) or None,
                   "bits": getattr(info, "bits_per_sample", None) or None,
                   "channels": getattr(info, "channels", None) or None}
    if audio.tags is not None:
        for key in TAG_KEYS:
            result.tags[key] = _first(_get(audio.tags, key))
        try:
            result.extras = read_extras(audio.tags, result.tags)
        except Exception:  # extra nunca impede a leitura principal
            pass
        try:
            result.extras.update(read_mbids(audio.tags))
        except Exception:
            pass
    return result


def _text(v) -> str | None:
    """Primeiro valor, também de bytes (UFID do ID3, campo livre do M4A)."""
    if isinstance(v, (list, tuple)):
        v = v[0] if v else None
    if isinstance(v, (bytes, bytearray)):
        v = bytes(v).decode("utf-8", "replace")
    return _first(v)


def read_mbids(tags) -> dict:
    """IDs do MusicBrainz e do AcoustID (só o primeiro valor de cada) de tags já abertas:
    ID3 cru (UFID + TXXX), M4A cru (campos livres) ou tags "easy"/Vorbis (pelo nome)."""
    out = dict.fromkeys(MBID_KEYS)
    if tags is None:
        return out
    if isinstance(tags, ID3):
        f = tags.get(MB_UFID)
        out["mb_recording"] = _text(f.data) if f else None
        for k in MBID_KEYS[1:]:
            f = tags.get(f"TXXX:{MBID_DESC[k]}")
            out[k] = _text(f.text) if f else None
        return out
    for k in MBID_KEYS:
        names = (MP4_FREEFORM + MBID_DESC[k],) if isinstance(tags, MP4Tags) else (MBID_NAMES[k],)
        for n in names:
            try:
                if n in tags:
                    out[k] = _text(tags[n])
                    break
            except (KeyError, ValueError, TypeError):
                pass
    return out


def _split_total(v: str | None) -> tuple[str | None, str | None]:
    """'3/12' -> ('3', '12')."""
    if not v or "/" not in v:
        return v, None
    n, _, t = v.partition("/")
    return n.strip() or None, t.strip() or None


def read_extras(tags, main: dict) -> dict:
    ex = dict.fromkeys(EXTRA_KEYS)
    main["tracknumber"], ex["tracktotal"] = _split_total(main.get("tracknumber"))
    main["discnumber"], ex["disctotal"] = _split_total(main.get("discnumber"))
    if isinstance(tags, ID3):
        for k, fr in ID3_EXTRA_FRAMES.items():
            f = tags.get(fr)
            ex[k] = _first(f.text) if f else None
        for k, desc in (("barcode", "BARCODE"), ("releasetype", "MusicBrainz Album Type")):
            f = tags.get(f"TXXX:{desc}")
            ex[k] = _first(f.text) if f else None
        return ex
    for k in EXTRA_KEYS:
        if ex.get(k):
            continue
        names = EXTRA_VORBIS.get(k, ()) + ((EXTRA_ID3[k],) if k in EXTRA_ID3 else ())
        for n in names:
            try:
                if n in tags:
                    ex[k] = _first(tags[n])
                    break
            except (KeyError, ValueError, TypeError):
                pass
    return ex
