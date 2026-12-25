"""Busca online gratuita, sem chave: Deezer, iTunes (Apple Music) e MusicBrainz."""
import json
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher

import httpx

import mlo
from mlo import i18n, sound
from mlo.analyze import SOUND_NOTE, TITLE_FEAT_RE, key, lead_artist, primary_artist
from mlo.tags import MBID_KEYS

API = "https://api.deezer.com"
ITUNES = "https://itunes.apple.com"
COUNTRY = i18n.system_country()  # loja do iTunes: a do país do Windows
MB = "https://musicbrainz.org/ws/2"
DISCOGS = "https://api.discogs.com"
LASTFM = "https://ws.audioscrobbler.com/2.0/"
SOURCES = {"deezer": "Deezer", "itunes": "iTunes", "musicbrainz": "MusicBrainz",
           "discogs": "Discogs", "lastfm": "Last.fm", "acoustid": "AcoustID"}
KEY_SOURCES = {"discogs": "discogs_token", "lastfm": "lastfm_key",
               "acoustid": "acoustid_key", "vagalume": "vagalume_key"}  # fontes que pedem chave do próprio usuário
KEYS: dict[str, str] = {}
_items: dict[tuple, dict] = {}  # resultados recentes (para "Usar este" sem buscar de novo)


DISABLED: dict[str, str] = {}  # fonte que recusou a chave/assinatura → motivo (até reiniciar ou trocar a chave)
LASTFM_DEAD_CODES = (10, 26, 33)  # chave inválida, chave suspensa, exige assinatura Pro


class SourceDisabled(Exception):
    """A fonte recusou a chave (ou pede assinatura): fica desligada. Não é falha da pesquisa."""


def disable(src: str, reason: str) -> None:
    DISABLED.setdefault(src, reason)


def set_keys(prefs: dict) -> None:
    """Chaves do usuário (Configurações). Ficam só no computador dele. Trocar a chave religa a fonte."""
    KEYS.clear()
    KEYS.update({k: (prefs.get(k) or "").strip() for k in KEY_SOURCES.values()})
    DISABLED.clear()


def active_sources() -> list[str]:
    return [s for s in SOURCES if (s not in KEY_SOURCES or KEYS.get(KEY_SOURCES[s])) and s not in DISABLED]
_client = None
_mb_lock = threading.Lock()
_mb_last = [0.0]


class Rate:
    """Espaça pedidos a uma fonte (vale para todas as threads juntas)."""

    def __init__(self, per_second: float):
        self.gap = 1.0 / per_second
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            t = max(now, self._next)
            self._next = t + self.gap
        if t > now:
            time.sleep(t - now)


    def pause(self, seconds: float) -> None:
        """A fonte pediu para esperar: todas as threads param por esse tempo."""
        with self._lock:
            self._next = max(self._next, time.monotonic() + seconds)


DEEZER_RATE = Rate(8)        # limite do Deezer: 50 pedidos / 5 s
ITUNES_RATE = Rate(1 / 3.1)  # iTunes: ~20 por minuto
DISCOGS_RATE = Rate(0.9)     # Discogs: 60 por minuto
LASTFM_RATE = Rate(4)
_albums: dict = {}           # álbuns do Deezer já baixados (faixas do mesmo álbum não repetem o pedido)
_albums_lock = threading.Lock()


def client() -> httpx.Client:
    global _client
    if _client is None:
        _client = httpx.Client(timeout=10, follow_redirects=True,
                               headers={"User-Agent": f"Tagwise/{mlo.__version__} ( https://github.com/DeleONwd94/tagwise-releases )"})
    return _client


class SearchError(Exception):
    """Não foi possível pesquisar (internet, limite da fonte...). Diferente de "não encontrado"."""


class SoundMismatch(Exception):
    """O nome bate, mas o som do arquivo é diferente da prévia: não preencher, só avisar."""

    def __init__(self, item: dict):
        super().__init__(f"{item.get('artist')} – {item.get('title')} ({SOURCES.get(item.get('source'), '')})")


def deezer_get(path: str, params: dict | None = None) -> dict:
    """O Deezer responde 200 com um erro dentro quando passa do limite: espera e tenta de novo."""
    for _ in range(4):
        DEEZER_RATE.wait()
        r = client().get(f"{API}/{path}", params=params)
        r.raise_for_status()
        d = r.json()
        err = d.get("error") if isinstance(d, dict) else None
        if not err or err.get("code") != 4:
            return d
        DEEZER_RATE.pause(5)
    raise SearchError("limite do Deezer")


def itunes_get(path: str, params: dict) -> dict:
    for attempt in range(3):
        ITUNES_RATE.wait()
        r = client().get(f"{ITUNES}/{path}", params=params)
        if r.status_code == 400 and params.get("country") not in (None, "US"):
            params = {**params, "country": "US"}  # país sem loja do iTunes
            continue
        if r.status_code not in (403, 429) or attempt == 2:
            break
        ITUNES_RATE.pause(20)
    r.raise_for_status()
    return r.json()


def reachable() -> bool:
    """Alguma fonte responde? (evita gastar minutos tentando sem internet)"""
    for url in (API, ITUNES, MB):
        try:
            client().get(url, timeout=6)
            return True
        except httpx.HTTPError:
            continue
    return False


_sleep = time.sleep  # os testes trocam por um falso, para não esperar de verdade


def retrying[T](fn: Callable[[], T], waits: tuple = (2, 5)) -> T:
    """Chama fn; se a rede falhar (ou a fonte responder 429/5xx), espera e tenta de novo.
    Qualquer outro erro (404, resposta inválida...) sobe na hora. Depois da última espera, o erro sobe."""
    for wait in waits:
        try:
            return fn()
        except httpx.TransportError:
            pass
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 429 and e.response.status_code < 500:
                raise
        _sleep(wait)
    return fn()


MB_BACKOFF = (5, 15)   # 503: espera e tenta de novo (o Retry-After do MusicBrainz vale mais)
MB_COOLDOWN = 600      # continuou 503: o MusicBrainz descansa 10 min (as outras fontes seguem)
_mb_block = [0.0]      # ninguém pede ao MusicBrainz antes disso (vale para todas as threads)
_mb_cool = [0.0]       # em descanso até aqui: falha na hora, sem perguntar


class SourceBusy(Exception):
    """A fonte está no limite de uso (continuou 503 depois de esperar). Não adianta insistir agora."""


def _retry_after(r: httpx.Response) -> float | None:
    try:
        return min(60.0, max(1.0, float(r.headers.get("Retry-After", ""))))
    except ValueError:
        return None


def _mb_get(path: str, params: dict) -> dict:
    """MusicBrainz exige no máximo 1 pedido por segundo. 503 = passou do limite (o IP de casa é dividido com
    outros apps): todas as threads esperam o mesmo prazo (Retry-After ou 5/15 s); se continuar, o MusicBrainz
    descansa 10 min e a pesquisa segue com as outras fontes (antes cada música esperava minutos)."""
    if time.monotonic() < _mb_cool[0]:
        raise SourceBusy("MusicBrainz no limite de uso")
    for attempt in range(len(MB_BACKOFF) + 1):
        wait = _mb_block[0] - time.monotonic()
        if wait > 0:
            _sleep(wait)  # fora da vez: as outras threads esperam o mesmo prazo, não um depois do outro
        with _mb_lock:
            gap = 1.05 - (time.monotonic() - _mb_last[0])
            if gap > 0:
                time.sleep(gap)
            try:
                r = client().get(f"{MB}/{path}", params={**params, "fmt": "json"})
            finally:
                _mb_last[0] = time.monotonic()
        if r.status_code != 503:
            break
        if attempt == len(MB_BACKOFF):
            _mb_cool[0] = time.monotonic() + MB_COOLDOWN
            raise SourceBusy("MusicBrainz no limite de uso")
        _mb_block[0] = max(_mb_block[0], time.monotonic() + (_retry_after(r) or MB_BACKOFF[attempt]))
    r.raise_for_status()
    return r.json()


# ---------- buscas por fonte ----------
def search(q: str, limit: int = 8) -> list[dict]:
    """Deezer (mantém o nome antigo por compatibilidade)."""
    out = []
    for t in deezer_get("search", {"q": q, "limit": limit}).get("data", []):
        out.append({"source": "deezer", "id": str(t["id"]), "title": t.get("title"),
                    "artist": t.get("artist", {}).get("name"), "album": t.get("album", {}).get("title"),
                    "cover": t.get("album", {}).get("cover_medium") or t.get("album", {}).get("cover_small"),
                    "duration": t.get("duration"), "preview": t.get("preview") or None,
                    "link": t.get("link")})
    return out


def _itunes_item(t: dict) -> dict:
    return {"source": "itunes", "id": str(t["trackId"]), "title": t.get("trackName"),
            "artist": t.get("artistName"), "album": t.get("collectionName"),
            "albumartist": t.get("collectionArtistName") or t.get("artistName"),
            "date": (t.get("releaseDate") or "")[:4] or None,
            "tracknumber": str(t["trackNumber"]) if t.get("trackNumber") else None,
            "discnumber": str(t["discNumber"]) if t.get("discNumber") else None,
            "genre": t.get("primaryGenreName"),
            "tracktotal": str(t["trackCount"]) if t.get("trackCount") else None,
            "disctotal": str(t["discCount"]) if t.get("discCount") else None,
            "cover": (t.get("artworkUrl100") or "").replace("100x100", "200x200") or None,
            "duration": round(t["trackTimeMillis"] / 1000) if t.get("trackTimeMillis") else None,
            "preview": t.get("previewUrl"), "link": t.get("trackViewUrl")}


def search_itunes(q: str, limit: int = 8) -> list[dict]:
    d = itunes_get("search", {"term": q, "entity": "song", "limit": limit, "country": COUNTRY})
    return [_itunes_item(t) for t in d.get("results", []) if t.get("trackId")]


def _mb_item(rec: dict) -> dict:
    credit = rec.get("artist-credit") or []
    artist = "".join((a.get("name") or a.get("artist", {}).get("name", "")) + (a.get("joinphrase") or "")
                     for a in credit) or None
    rels = rec.get("releases") or []
    # prefere álbum oficial; senão o primeiro
    rel = next((x for x in rels if x.get("status") == "Official"), rels[0] if rels else {})
    media = (rel.get("media") or [{}])[0]
    track = (media.get("track") or [{}])[0]
    rg_artist = (rel.get("artist-credit") or [{}])[0].get("name")
    tags = sorted(rec.get("tags") or [], key=lambda t: -t.get("count", 0))
    return {"source": "musicbrainz", "id": rec["id"], "title": rec.get("title"), "artist": artist,
            "album": rel.get("title"), "albumartist": rg_artist or artist,
            "date": (rel.get("date") or rec.get("first-release-date") or "")[:4] or None,
            "tracknumber": track.get("number"), "discnumber": str(media["position"]) if media.get("position") else None,
            "genre": tags[0]["name"].title() if tags else None, "cover": None,
            "cover_hi": f"https://coverartarchive.org/release/{rel['id']}/front-500" if rel.get("id") else None,
            "duration": round(rec["length"] / 1000) if rec.get("length") else None,
            "preview": None, "link": f"https://musicbrainz.org/recording/{rec['id']}"}


def search_musicbrainz(q: str, limit: int = 6) -> list[dict]:
    d = _mb_get("recording", {"query": q, "limit": limit})
    return [_mb_item(r) for r in d.get("recordings", [])]


# ---------- fontes com chave do usuário ----------
def _mmss(v: str | None) -> int | None:
    try:
        m, sec = (v or "").split(":")[-2:]
        return int(m) * 60 + int(sec)
    except ValueError:
        return None


def _discogs_get(path: str, params: dict | None = None) -> dict:
    DISCOGS_RATE.wait()
    r = client().get(f"{DISCOGS}/{path}", params={**(params or {}), "token": KEYS.get("discogs_token", "")})
    if r.status_code in (401, 403):
        try:
            msg = str(r.json().get("message") or "")
        except ValueError:
            msg = ""  # página de erro (proxy, Cloudflare...): não é a chave, não desliga
        if re.search(r"token|authenticat|consumer|key", msg, re.I):
            disable("discogs", msg)
            raise SourceDisabled(f"Discogs: {msg}")
    r.raise_for_status()
    return r.json()


def _discogs_artist(names: list) -> str | None:
    out = "".join(re.sub(r" \(\d+\)$", "", a.get("anv") or a.get("name", "")) +
                  (f" {a['join']} " if a.get("join") and a["join"] != "," else (", " if a.get("join") else ""))
                  for a in names or [])
    return re.sub(r"\s+", " ", out).strip(" ,") or None


def _discogs_track(rel: dict, q: str) -> dict | None:
    """Acha a faixa do lançamento que mais bate com a busca."""
    kq = key(q)
    tracks = [t for t in rel.get("tracklist") or [] if t.get("type_", "track") == "track" and t.get("title")]
    best = max(tracks, key=lambda t: len(key(t["title"])) if key(t["title"]) and key(t["title"]) in kq else -1,
               default=None)
    if not best or key(best["title"]) not in kq:
        return None
    pos = best.get("position") or ""
    imgs = rel.get("images") or []
    artist = _discogs_artist(best.get("artists")) or _discogs_artist(rel.get("artists"))
    it = {"source": "discogs", "id": f"{rel['id']}-{pos}", "title": best["title"], "artist": artist,
          "album": rel.get("title"), "albumartist": _discogs_artist(rel.get("artists")) or artist,
          "date": str(rel["year"]) if rel.get("year") else None,
          "tracknumber": pos if pos.isdigit() else None, "discnumber": None,
          "genre": ((rel.get("styles") or rel.get("genres") or [None])[0]),
          "cover": (imgs[0].get("uri150") if imgs else None),
          "cover_hi": (imgs[0].get("uri") if imgs else None),
          "duration": _mmss(best.get("duration")), "preview": None, "link": rel.get("uri")}
    _items[("discogs", it["id"])] = it
    return it


def search_discogs(q: str, limit: int = 3) -> list[dict]:
    found = _discogs_get("database/search", {"q": q, "type": "release", "per_page": 5}).get("results", [])
    out, seen = [], set()
    for r in found:
        if len(out) >= limit or r.get("master_id") in seen:
            continue
        seen.add(r.get("master_id") or r["id"])
        t = _discogs_track(_discogs_get(f"releases/{r['id']}"), q)
        if t:
            out.append(t)
    return out


def _lastfm(method: str, **params) -> dict:
    LASTFM_RATE.wait()
    r = client().get(LASTFM, params={"method": method, "api_key": KEYS.get("lastfm_key", ""),
                                     "format": "json", **params})
    d = r.json()
    if "error" in d:
        msg = d.get("message", "erro Last.fm")
        if d.get("error") in LASTFM_DEAD_CODES:
            disable("lastfm", msg)
            raise SourceDisabled(f"Last.fm: {msg}")
        raise ValueError(msg)
    return d


def _lastfm_info(artist: str, title: str) -> dict | None:
    t = _lastfm("track.getInfo", artist=artist, track=title, autocorrect=1).get("track")
    if not t:
        return None
    alb = t.get("album") or {}
    img = next((i["#text"] for i in reversed(alb.get("image") or []) if i.get("#text")), None)
    tags = (t.get("toptags") or {}).get("tag") or []
    it = {"source": "lastfm", "id": f"{t['artist']['name']}|||{t['name']}", "title": t.get("name"),
          "artist": t["artist"]["name"], "album": alb.get("title"), "albumartist": alb.get("artist"),
          "date": None, "tracknumber": pos if (pos := (alb.get("@attr") or {}).get("position", "")).isdigit()
          and pos != "0" else None,
          "discnumber": None, "genre": tags[0]["name"].title() if tags else None,
          "cover": img, "cover_hi": img,
          "duration": round(int(t["duration"]) / 1000) if str(t.get("duration") or "0") not in ("0", "") else None,
          "preview": None, "link": t.get("url")}
    _items[("lastfm", it["id"])] = it
    return it


def search_lastfm(q: str, limit: int = 3) -> list[dict]:
    hits = (_lastfm("track.search", track=q, limit=5).get("results") or {}).get("trackmatches", {}).get("track") or []
    out = []
    for h in hits[:limit]:
        it = _lastfm_info(h.get("artist", ""), h.get("name", ""))
        if it:
            out.append(it)
    return out


SEARCHERS = {"deezer": search, "itunes": search_itunes, "musicbrainz": search_musicbrainz,
             "discogs": search_discogs, "lastfm": search_lastfm}


LRCLIB = "https://lrclib.net/api/get"
LRCLIB_SEARCH = "https://lrclib.net/api/search"
VAGALUME = "https://api.vagalume.com.br/search.php"
VAGALUME_RATE = Rate(2)
LRCLIB_RATE = Rate(2)  # com 4/s o LRCLIB recusava metade dos pedidos (erro 429)


VERSION_TAIL = re.compile(r"\s+-\s+(ao vivo|live|ac[uú]stic[oa]|vers[aã]o|remix|remaster).*$", re.I)


def _song_name(title: str | None) -> str:
    """Só o nome da música: 'Adultério - Ao Vivo' e 'Adultério (Ao Vivo) (Ao Vivo)' -> 'Adultério'"""
    t = re.sub(r"[\(\[].*?[\)\]]", "", title or "")
    t = TITLE_FEAT_RE.sub("", VERSION_TAIL.sub("", t)).strip(" -")
    return t or (title or "")


def _artist_in(a: str | None, b: str | None) -> bool:
    """O artista principal de um aparece inteiro no outro ('Pedro Paulo & Alex' em 'Pedro Paulo & Alex, Loubet')."""
    ka, kb = key(lead_artist(a)), key(lead_artist(b))
    fa, fb = f" {key(a)} ", f" {key(b)} "
    return bool(ka and kb) and (f" {ka} " in fb or f" {kb} " in fa)


def _lrclib(url: str, params: dict):
    for attempt in range(5):
        LRCLIB_RATE.wait()
        r = client().get(url, params=params)
        if r.status_code not in (429, 503):
            break
        after = r.headers.get("retry-after", "")
        LRCLIB_RATE.pause(min(60, int(after)) if after.isdigit() else 5 * 2 ** attempt)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


def find_lyrics(prop: dict, dur: float | None) -> str | None:
    """Letra: LRCLIB (exata, depois aproximada) e Vagalume, se o usuário tiver chave.
    Prefere a sincronizada (karaokê). Se a duração não bate, só o texto: sincronizada ficaria fora do tempo."""
    artist, title = primary_artist(prop.get("artist")), prop.get("title")
    if not artist or not title:
        return None
    text = _lyrics_exact(artist, title, prop, dur) or _lyrics_near(prop.get("artist"), title, dur)
    if not text and KEYS.get("vagalume_key"):
        text = _lyrics_vagalume(artist, title)
    return text


def _lyrics_near(artist: str, title: str, dur: float | None) -> str | None:
    name = _song_name(title)
    hits = []
    for x in _lrclib(LRCLIB_SEARCH, {"artist_name": lead_artist(artist), "track_name": name}) or []:
        if x.get("instrumental") or not (x.get("syncedLyrics") or x.get("plainLyrics")):
            continue
        if key(_song_name(x.get("trackName"))) != key(name) or not _artist_in(artist, x.get("artistName")):
            continue
        diff = abs(x["duration"] - dur) if dur and x.get("duration") else 30
        if diff <= 60:  # mais que isso deve ser outra música ou um pot-pourri
            hits.append((diff, not x.get("syncedLyrics"), x))
    if not hits:
        return None
    diff, _, x = min(hits, key=lambda h: h[:2])
    if diff <= 2 and x.get("syncedLyrics"):
        return x["syncedLyrics"].strip()
    text = x.get("plainLyrics") or re.sub(r"\[\d+:\d+(?:[.:]\d+)?\]\s?", "", x["syncedLyrics"])
    return text.strip() or None


def _vagalume(artist: str, title: str) -> dict:
    VAGALUME_RATE.wait()
    r = client().get(VAGALUME, params={"art": artist, "mus": title, "apikey": KEYS.get("vagalume_key", "")})
    if r.status_code >= 500:
        raise SearchError("Vagalume fora do ar agora")
    r.raise_for_status()
    return r.json()


def _lyrics_vagalume(artist: str, title: str) -> str | None:
    try:
        d = _vagalume(artist, _song_name(title))
    except (httpx.HTTPError, ValueError) as e:
        raise SearchError("sem resposta do Vagalume") from e
    if d.get("type") != "exact" or not _artist_in(artist, (d.get("art") or {}).get("name")):
        return None
    m = next((m for m in d.get("mus") or [] if key(_song_name(m.get("name"))) == key(_song_name(title))), None)
    return (m.get("text") or "").strip() or None if m else None


def _lyrics_exact(artist: str, title: str, prop: dict, dur: float | None) -> str | None:
    params = {"artist_name": artist, "track_name": title}
    if prop.get("album"):
        params["album_name"] = prop["album"]
    if dur:
        params["duration"] = int(round(dur))
    d = _lrclib(LRCLIB, params)
    if not d or d.get("instrumental"):
        return None
    return (d.get("syncedLyrics") or d.get("plainLyrics") or "").strip() or None


def test_key(source: str) -> str:
    """Faz uma busca simples para conferir a chave. Devolve mensagem de erro ou ''."""
    if source == "acoustid":
        from mlo import fingerprint
        return fingerprint.test_key(KEYS.get("acoustid_key", ""))
    try:
        if source == "discogs":
            _discogs_get("database/search", {"q": "Marília Mendonça", "per_page": 1})
        elif source == "vagalume":
            _vagalume("Marília Mendonça", "Infiel")
        elif source == "lastfm":
            _lastfm("track.search", track="Evidências", limit=1)
        else:
            return "fonte desconhecida"
    except SourceDisabled as e:
        DISABLED.pop(source, None)  # é só um teste: quem desliga de verdade é a pesquisa
        return ("a Last.fm agora exige assinatura Pro para pesquisar" if "Pro" in str(e)
                else "chave recusada")
    except httpx.HTTPStatusError as e:
        return "chave recusada" if e.response.status_code in (401, 403) else f"erro {e.response.status_code}"
    except Exception as e:
        return "chave recusada" if "API key" in str(e) else (str(e) or type(e).__name__)
    return ""


def _same(a: dict, b: dict) -> bool:
    ta, tb = key(a.get("title")), key(b.get("title"))
    aa, ab = key(primary_artist(a.get("artist"))), key(primary_artist(b.get("artist")))
    return bool(ta and tb and aa and ab) and (ta.startswith(tb) or tb.startswith(ta)) and (aa in ab or ab in aa)


def same_title_by_sound(title: str | None, hit: dict) -> bool:
    """O título da tag é o que o som (AcoustID) diz? Aceita o artista colado na frente, como nos vídeos:
    'twenty one pilots: Stressed Out' / 'Oasis - Fade Away'."""
    want, artist = key(hit.get("title")), key(primary_artist(hit.get("artist")))
    if not want or not title:
        return False
    if key(title) == want:
        return True
    m = re.match(r"^(.+?)\s*(?::|\s-\s|\s–\s)\s*(.+)$", title)
    return bool(m and artist and artist in key(m.group(1)) and key(m.group(2)) == want)


def _typo(a: dict, b: dict, duration: float | None) -> bool:
    """Erro de digitação no título ('Nessa Horas' × 'Nessas Horas'): só com mesmo artista e duração quase igual."""
    if not duration or not b.get("duration") or abs(duration - b["duration"]) > 2:
        return False
    ta, tb = (key(re.sub(r"[\(\[].*?[\)\]]", "", x.get("title") or "")) for x in (a, b))
    if min(len(ta), len(tb)) < 6 or re.findall(r"\d+", ta) != re.findall(r"\d+", tb):
        return False
    return _same(dict(a, title="x"), dict(b, title="x")) and SequenceMatcher(None, ta, tb).ratio() >= 0.85


def search_all(q: str, duration: float | None = None, prop: dict | None = None) -> tuple[list[dict], list[str]]:
    """Busca nas 3 fontes ao mesmo tempo. Devolve (resultados, erros).
    Ordem: bate com seu arquivo > confirmado em outra fonte > duração mais próxima."""
    results, errors = [], []
    names = [n for n in active_sources() if n in SEARCHERS]
    with ThreadPoolExecutor(len(names)) as ex:
        futs = {name: ex.submit(SEARCHERS[name], q) for name in names}
        for name, f in futs.items():
            try:
                results += f.result()
            except Exception as e:
                errors.append(f"{SOURCES[name]} indisponível ({type(e).__name__})")
    for r in results:
        r["agree"] = sorted({o["source"] for o in results if o["source"] != r["source"] and _same(r, o)})
        r["diff"] = round(r["duration"] - duration) if duration and r.get("duration") else None
        r["match"] = bool(prop) and _same(r, prop)
    order = list(SOURCES)
    results.sort(key=lambda r: (not r["match"], -len(r["agree"]), abs(r["diff"]) if r["diff"] is not None else 30,
                                order.index(r["source"])))
    return results, errors


# ---------- detalhes completos ----------
def deezer_album(album_id) -> dict:
    """Álbum do Deezer (com cache: as faixas do mesmo álbum pedem uma vez só)."""
    album_id = str(album_id)
    with _albums_lock:
        if album_id in _albums:
            return _albums[album_id]
    album = deezer_get(f"album/{album_id}")
    if "error" in album:
        return {}
    with _albums_lock:
        if len(_albums) > 500:
            _albums.clear()
        _albums[album_id] = album
    return album


def track_details(track_id) -> dict:
    t = deezer_get(f"track/{track_id}")
    if "error" in t:
        raise ValueError(t["error"].get("message", "erro Deezer"))
    album = deezer_album(t["album"]["id"]) if t.get("album", {}).get("id") else {}
    genres = (album.get("genres") or {}).get("data") or []
    rtype = album.get("record_type")
    return {
        "title": t.get("title"),
        "artist": t.get("artist", {}).get("name"),
        "album": t.get("album", {}).get("title"),
        "albumartist": (album.get("artist") or {}).get("name") or t.get("artist", {}).get("name"),
        "date": (t.get("release_date") or album.get("release_date") or "")[:4] or None,
        "tracknumber": str(t["track_position"]) if t.get("track_position") else None,
        "discnumber": str(t["disk_number"]) if t.get("disk_number") else None,
        "genre": genres[0]["name"] if genres else None,
        "cover": album.get("cover_xl") or t.get("album", {}).get("cover_big"),
        "tracktotal": str(album["nb_tracks"]) if album.get("nb_tracks") else None,
        "isrc": t.get("isrc") or None,
        "label": album.get("label") or None,
        "releasetype": RELEASE_TYPES.get(rtype, rtype) if rtype else None,
        "barcode": album.get("upc") or None,
    }


RELEASE_TYPES = {"album": "album", "ep": "ep", "single": "single", "compile": "compilation"}
DETAIL_KEYS = ("title", "artist", "album", "albumartist", "date", "tracknumber", "discnumber", "genre",
               "tracktotal", "disctotal", "isrc", "label", "releasetype", "barcode") + MBID_KEYS


def details(source: str, item_id: str) -> dict:
    if source == "deezer":
        return track_details(item_id)
    if source == "itunes":
        res = itunes_get("lookup", {"id": item_id, "country": COUNTRY}).get("results", [])
        if not res:
            raise ValueError("não encontrado no iTunes")
        it = _itunes_item(res[0])
    elif source == "musicbrainz":
        it = _mb_item(_mb_get(f"recording/{item_id}", {"inc": "artist-credits+releases+media+tags"}))
    elif (source, item_id) in _items:
        it = _items[(source, item_id)]
    elif source == "discogs":
        rel_id, _, pos = item_id.partition("-")
        rel = _discogs_get(f"releases/{rel_id}")
        t = next((x for x in rel.get("tracklist") or [] if x.get("position") == pos), None)
        it = _discogs_track(rel, t["title"]) if t else None
    elif source == "lastfm":
        artist, _, title = item_id.partition("|||")
        it = _lastfm_info(artist, title)
    else:
        raise ValueError("fonte desconhecida")
    if not it:
        raise ValueError("não encontrado")
    return detail_of(it)


def detail_of(it: dict) -> dict:
    """Campos de tag + capa em alta resolução de um resultado de busca."""
    d = {k: it.get(k) for k in DETAIL_KEYS}
    cover = it.get("cover_hi") or it.get("cover")
    if cover and it.get("source") == "itunes":
        cover = cover.replace("200x200", "600x600")
    d["cover"] = cover
    return d


RELEASE_KEYS = ("tracktotal", "disctotal", "label", "releasetype", "barcode")
ALBUM_KEYS = RELEASE_KEYS + ("tracknumber", "discnumber", "albumartist", "date")


def same_album(a: str | None, b: str | None) -> bool:
    """Mesmo álbum, com ou sem complemento: 'Human' e 'Human (Deluxe)'."""
    def base(s):
        t = re.sub(r"\s*[\(\[].*?[\)\]]", "", s or "")
        t = re.sub(r"\s+-\s+(ep|single|deluxe.*|ao vivo|live|remaster.*)$", "", t, flags=re.I)
        return key(t) or key(s)
    ka, kb = base(a), base(b)
    return bool(ka and kb) and ka == kb


def differences(row: dict, d: dict) -> str | None:
    """O que a internet diz de diferente do que será gravado (só aviso: quem decide é o usuário)."""
    out = []
    ka, kb = key(row.get("album")), key(d.get("album"))
    if ka and kb and not same_album(row["album"], d["album"]):
        # a mesma música sai em vários álbuns: só avisa se 2 fontes concordam e nenhuma diz o álbum do arquivo
        others = d.get("albums") or []
        agree = [a for a in others if same_album(a, d["album"])]
        if len(agree) >= 2 and not any(same_album(a, row["album"]) for a in others) and not row.get("album_fix"):
            out.append(f"álbum “{d['album']}”")  # outro lançamento: ano e faixa não são comparáveis
    else:
        ya, yb = str(row.get("date") or "")[:4], str(d.get("date") or "")[:4]
        if ya and yb and ya != yb:
            out.append(f"ano {yb}")
        ta, tb = str(row.get("tracknumber") or ""), str(d.get("tracknumber") or "")
        if ka and ka == kb and ta.isdigit() and tb.isdigit() and int(ta) != int(tb):
            out.append(f"faixa {tb}")
    return "Online diz: " + ", ".join(out) if out else None


def apply_details(conn: sqlite3.Connection, file_id: int, d: dict, only_missing: bool = False,
                  source: str = "deezer", agree: list[str] | None = None, compare: bool = False) -> bool:
    """compare=True anota as diferenças. Devolve se havia alguma."""
    row = dict(conn.execute("SELECT * FROM proposals WHERE file_id=?", (file_id,)).fetchone())
    if compare and not row.get("album_fix"):  # refazendo: dados do álbum achados antes são achados de novo
        orig = conn.execute("SELECT * FROM tags_original WHERE file_id=?", (file_id,)).fetchone()
        if orig:
            row.update({k: orig[k] for k in RELEASE_KEYS})
    other = only_missing and row.get("album") and d.get("album") and not same_album(row["album"], d["album"])
    for k, v in d.items():
        if other and k in ALBUM_KEYS:
            continue  # é de outro álbum: gravadora, código de barras, faixa... não servem para este
        if k in DETAIL_KEYS and v and (not only_missing or not row.get(k)):
            row[k] = v
    diff = differences(row, d) if compare else None
    if d.get("cover") and (not only_missing or not row.get("cover")):
        row["cover"] = d["cover"]
    issues = [i for i in json.loads(row["issues"]) if not i.startswith(("Sem ", "Confirmado"))]
    names = [SOURCES[source]] + [SOURCES[a] for a in (agree or []) if a in SOURCES]
    issues.append(f"Confirmado em {len(names)} fontes ({' + '.join(names)})" if len(names) > 1
                  else f"Confirmado no {names[0]}")
    if d.get("sound"):
        issues = [i for i in issues if not i.startswith(("Som ", "Nome bate"))]
        if d["sound"] == "ok":  # a prévia oficial decidiu: o nome errado é o da outra música
            issues = [i for i in issues if not i.startswith(SOUND_NOTE)]
        issues.append("Som confirmado" if d["sound"] == "ok" else "Som não conferido (sem prévia)")
    if compare:
        issues = [i for i in issues if not i.startswith("Online diz")] + ([diff] if diff else [])
    conf = 100 if len(names) > 1 or d.get("sound") == "ok" else 90
    with conn:
        conn.execute(
            f"""UPDATE proposals SET {', '.join(f'{k}=?' for k in DETAIL_KEYS)},cover=?,issues=?,confidence=?,
               source=? WHERE file_id=?""",
            (*(row.get(k) for k in DETAIL_KEYS), row.get("cover"),
             json.dumps(issues, ensure_ascii=False), max(row["confidence"], conf), source, file_id))
    return bool(diff)


# ---------- identificação automática (em lote) ----------
def _matches(cands: list[dict], prop: dict, duration: float | None) -> list[dict]:
    """Os que batem em nome e duração; os do mesmo álbum do arquivo primeiro."""
    ok = [c for c in cands if _same(c, prop)
          and (not duration or not c.get("duration") or abs(duration - c["duration"]) <= 4)]
    ok = ok or [c for c in cands if _typo(prop, c, duration)]
    return sorted(ok, key=lambda c: not same_album(c.get("album"), prop.get("album")))


def _pick(cands: list[dict], prop: dict, duration: float | None) -> dict | None:
    """O primeiro que bate; se algum for do mesmo álbum do arquivo, ele (a mesma música sai em coletâneas)."""
    return next(iter(_matches(cands, prop, duration)), None)


def _choose(cands: list[dict], prop: dict, duration: float | None) -> dict | None:
    """Como _pick, mas conferindo o som com a prévia (c["sound"]: ok, bad ou none)."""
    ok = _matches(cands, prop, duration)
    if not ok or "_song" not in prop:
        return ok[0] if ok else None
    song = prop["_song"]() if any(c.get("preview") for c in ok) else None
    measured = []
    for c in ok if song else []:
        d = sound.distance(song, sound.preview(c["preview"])) if c.get("preview") else None
        if d is not None:
            prop["_sound_d"] = min(d, prop.get("_sound_d", d))  # só para o painel “processando agora”
        if d is not None and d <= sound.LIMIT:
            return dict(c, sound="ok")  # na ordem: o do mesmo álbum vem primeiro
        if d is not None:
            measured.append((d, c))
    if measured:
        return dict(min(measured, key=lambda m: m[0])[1], sound="bad")
    return dict(ok[0], sound="none")


def best_match(prop: dict, duration: float | None) -> dict | None:
    """Deezer: só aceita quando título e artista batem e a duração é parecida."""
    q = f"{primary_artist(prop['artist']) or ''} {prop['title'] or ''}".strip()
    if not q:
        return None
    return _choose(search(q, 10), prop, duration)


def _query(prop: dict) -> str:
    return f"{primary_artist(prop.get('artist')) or ''} {prop.get('title') or ''}".strip()


def find_confirmation(prop: dict, dur: float | None) -> str | None:
    """Só rede (pode rodar em paralelo): outra fonte que concorda com os dados salvos."""
    q = _query(prop)
    if not q:
        return None
    failed, answered = [], 0
    for src, fn in (("musicbrainz", lambda: search_musicbrainz(q, 5)), ("itunes", lambda: search_itunes(q, 5))):
        if src == prop.get("source"):
            continue  # a confirmação tem que vir de outra fonte
        try:
            if _pick(retrying(fn), prop, dur):
                return src
            answered += 1
        except Exception:
            failed.append(SOURCES[src])
    if failed and not answered:
        raise SearchError("sem resposta de " + ", ".join(failed))
    return None


def confirm_file(conn: sqlite3.Connection, file_id: int) -> bool:
    """Segunda opinião para quem já foi achado (ex.: no modo rápido), sem consultar o Deezer de novo:
    compara os dados salvos com o MusicBrainz (1 pedido/s) e, se não achar, com o iTunes (~20/min)."""
    row = conn.execute(
        "SELECT p.*, f.duration FROM proposals p JOIN files f ON f.id=p.file_id WHERE p.file_id=?",
        (file_id,)).fetchone()
    if not row or row["edited"] or row["source"] in (None, "local") or row["confidence"] >= 100:
        return False
    src = find_confirmation(dict(row), row["duration"])
    if src:
        apply_details(conn, file_id, {}, only_missing=True, source=row["source"], agree=[src])
    return bool(src)


def find_match(prop: dict, dur: float | None, fast: bool = False) -> tuple | None:
    """Só rede (roda em paralelo). Devolve (fonte, detalhes, fontes que concordam) ou None se não achou.
    Rápido: para na primeira fonte que achar (Deezer, iTunes, MusicBrainz, Discogs, Last.fm).
    Completo: pergunta a todas. Levanta SearchError se não achou e alguma fonte não respondeu."""
    q = _query(prop)
    if not q:
        return None
    hits: list[tuple[str, dict]] = []
    failed: list[str] = []
    answered = 0
    bad = None
    for src in ("deezer", "itunes", "musicbrainz", "discogs", "lastfm"):
        if src not in active_sources():
            continue
        try:
            def ask(src=src):  # uma tentativa completa nesta fonte (busca + detalhes)
                if src == "deezer":
                    m = best_match(prop, dur)
                else:
                    m = _choose(SEARCHERS[src](q, 2 if src in KEY_SOURCES else 5), prop, dur)
                if m and m.get("sound") == "bad":
                    return m, None
                return m, (None if not m else track_details(m["id"]) if src == "deezer" else detail_of(m))
            m, d = retrying(ask)  # rede ruim / 503: tenta de novo antes de dar a fonte como sem resposta
            answered += 1
            if m and m.get("sound") == "bad":
                bad = bad or m
                continue
        except SourceDisabled:
            continue  # recusou a chave: fica desligada e não conta como falha
        except Exception:
            failed.append(SOURCES[src])
            continue
        if d:
            if m.get("sound"):
                d = dict(d, sound=m["sound"])
            hits.append((src, d))
            if fast and not (bad and d.get("sound") != "ok"):
                break
    if bad:  # alguma fonte mostrou som diferente: só vale quem foi confirmado pelo som
        hits = [h for h in hits if h[1].get("sound") == "ok"]
        if not hits:
            raise SoundMismatch(bad)
    hits.sort(key=lambda h: h[1].get("sound") != "ok")
    if not hits:
        if failed and not answered:  # alguma fonte respondeu "não tenho": é não encontrada, não falha
            raise SearchError("sem resposta de " + ", ".join(failed))
        return None
    source, best = hits[0][0], dict(hits[0][1])
    for _, d in hits[1:]:  # as outras fontes completam o que faltar (dados do álbum só se for o mesmo álbum)
        same = same_album(best.get("album"), d.get("album"))
        for k, v in d.items():
            if v and not best.get(k) and (same or k in ("genre", "cover", "isrc")):
                best[k] = v
    best["albums"] = [d["album"] for _, d in hits if d.get("album")]
    return source, best, [src for src, _ in hits[1:]]


def identify_file(conn: sqlite3.Connection, file_id: int, fast: bool = False) -> bool:
    row = conn.execute(
        "SELECT p.*, f.duration FROM proposals p JOIN files f ON f.id=p.file_id WHERE p.file_id=?",
        (file_id,)).fetchone()
    if not row or row["edited"] or not row["title"]:
        return False
    res = find_match(dict(row), row["duration"], fast)
    if res:
        apply_details(conn, file_id, res[1], only_missing=True, source=res[0], agree=res[2])
    return bool(res)
