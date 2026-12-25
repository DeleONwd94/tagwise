"""MusicBrainz depois do reconhecimento pelo som: escolhe o lançamento certo da gravação.

O AcoustID diz qual é a gravação, mas não o álbum: a mesma música sai no álbum de estúdio, em
singles, ao vivo e em coletâneas. Aqui se escolhe o álbum de estúdio original (o mais antigo),
o mesmo para as músicas de uma pasta, e dele vêm faixa, disco, ano, gravadora e código de barras."""
import json
import sqlite3
import threading
import time
import zlib
from pathlib import Path

import httpx

from mlo import online

BATCH = 25  # gravações por busca
EXCLUDED = {"compilation", "live", "soundtrack", "remix", "dj-mix"}
PRIMARY = {"album": 0, "ep": 1, "single": 2}

_releases: dict[str, dict] = {}  # release id → JSON completo (não muda; vale pela sessão toda)


CACHE_DAYS = 90  # depois disso pergunta de novo: o MusicBrainz é corrigido pelas pessoas
_cache: dict[str, Path | None] = {"path": None}  # None (testes) = sem cache em disco
_cache_lock = threading.Lock()


def use_cache(path: Path | None) -> None:
    """Respostas guardadas em disco: uma biblioteca grande leva horas (1 pedido por segundo) e o que já foi
    respondido não se perde se o app fechar. É só um cache: com problema, segue sem ele."""
    _cache["path"] = path
    try:
        _sql("DELETE FROM recordings WHERE at < ?", (time.time() - CACHE_DAYS * 86400,))
    except sqlite3.Error:
        _cache["path"] = None


def forget() -> None:
    """Ler tudo de novo: pergunta outra vez também ao MusicBrainz."""
    try:
        _sql("DELETE FROM recordings")
    except sqlite3.Error:
        pass


def _sql(sql: str, *rows: tuple) -> list:
    if not _cache["path"]:
        return []
    with _cache_lock:
        c = sqlite3.connect(str(_cache["path"]), timeout=30)
        try:
            with c:
                c.execute("CREATE TABLE IF NOT EXISTS recordings(id TEXT PRIMARY KEY, at REAL, data BLOB)")
                if len(rows) > 1:
                    c.executemany(sql, rows)
                    return []
                return c.execute(sql, rows[0] if rows else ()).fetchall()
        finally:
            c.close()


def _cached(ids: list[str]) -> dict[str, dict]:
    out = {}
    try:
        for s in range(0, len(ids), 500):
            part = ids[s:s + 500]
            for rid, data in _sql(f"SELECT id, data FROM recordings WHERE id IN ({','.join('?' * len(part))})", tuple(part)):
                out[rid] = json.loads(zlib.decompress(data))
    except (sqlite3.Error, zlib.error, ValueError):
        return {}
    return out


def _known(ids: list[str]) -> set[str]:
    """Quais já estão guardadas (sem abrir o conteúdo)."""
    try:
        return {r for s in range(0, len(ids), 500) for (r,) in _sql(
            f"SELECT id FROM recordings WHERE id IN ({','.join('?' * len(ids[s:s + 500]))})", tuple(ids[s:s + 500]))}
    except sqlite3.Error:
        return set()


def recordings(rids: list[str]) -> dict[str, dict]:
    """Gravações (com lançamentos, faixa e disco) de várias ids, até 25 por busca. As já guardadas em
    disco não são pedidas de novo."""
    ids = list(dict.fromkeys(i for i in rids if i))
    out = _cached(ids)
    ids = [i for i in ids if i not in out]
    new = _ask_recordings(ids)
    if new:
        try:
            _sql("INSERT OR REPLACE INTO recordings VALUES(?,?,?)",
                 *[(k, time.time(), zlib.compress(json.dumps(v).encode())) for k, v in new.items()])
        except sqlite3.Error:
            pass
    return {**out, **new}


def _ask_recordings(ids: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for start in range(0, len(ids), BATCH):
        q = "rid:(" + " OR ".join(ids[start:start + BATCH]) + ")"
        d = online.retrying(lambda: online._mb_get("recording", {"query": q, "limit": 100}))
        for r in d.get("recordings") or []:
            if r.get("id"):
                out[r["id"]] = r
    for rid in ids:  # fora da busca (id unida a outra, índice atrasado): consulta direta, até 25 lançamentos
        if rid not in out:
            try:
                r = online.retrying(lambda: online._mb_get(
                    f"recording/{rid}", {"inc": "releases+release-groups+media+artist-credits"}))
            except httpx.HTTPStatusError as e:
                if e.response.status_code != 404:
                    raise
                continue
            if r:
                out[rid] = r  # pela id pedida, mesmo se o MusicBrainz devolver a nova
    return out


def release(release_id: str) -> dict:
    """Lançamento completo (gravadora, código de barras, ISRC, discos); {} se não existe mais."""
    if release_id not in _releases:
        try:
            _releases[release_id] = online.retrying(lambda: online._mb_get(
                f"release/{release_id}", {"inc": "recordings+artist-credits+labels+isrcs+release-groups+media"}))
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 404:
                raise
            _releases[release_id] = {}
    return _releases[release_id]


def _secondary(types) -> set[str]:
    return {str(t).lower() for t in types or []}


def _studio_rank(primary: str | None, secondary) -> tuple:
    """Menor = melhor: sem tipo excluído (ao vivo, coletânea...), sem tipo secundário, álbum > EP > single."""
    sec = _secondary(secondary)
    return bool(sec & EXCLUDED), bool(sec), PRIMARY.get(str(primary or "").lower(), 3)


def pick_release(rec: dict, prefer_album: str | None = None, prefer_rg: str | None = None) -> dict | None:
    """O lançamento da gravação: o do mesmo grupo da pasta, o do álbum do arquivo, senão o álbum de
    estúdio oficial mais antigo. Sem status conta como não oficial só se houver algum oficial."""
    rels = rec.get("releases") or []
    official = [r for r in rels if str(r.get("status") or "").lower() == "official"]
    cands = official or rels
    if not cands:
        return None

    def rank(r):
        rg = r.get("release-group") or {}
        date = r.get("date") or ""
        return (not (prefer_rg and rg.get("id") == prefer_rg),
                not (prefer_album and online.same_album(r.get("title"), prefer_album)),
                *_studio_rank(rg.get("primary-type"), rg.get("secondary-types")),
                not date, date)
    return min(cands, key=rank)


def _credit(ac) -> str | None:
    return "".join((a.get("name") or (a.get("artist") or {}).get("name") or "") + (a.get("joinphrase") or "")
                   for a in ac or []) or None


def _date(s: str | None) -> str | None:
    """YYYY ou YYYY-MM-DD (só ano e mês vira só o ano)."""
    s = (s or "").strip()
    return s if len(s) == 10 else (s[:4] or None)


def _str(v) -> str | None:
    return str(v) if v not in (None, "") else None


def _position(m: dict, t: dict) -> int | None:
    """Número da faixa no disco. O "number" do MusicBrainz no vinil é o lado ("A1", "B2"): não serve
    para tag nem nome de arquivo. Vale a posição; na busca, que às vezes não a traz, track-offset + 1."""
    if isinstance(t.get("position"), int):
        return t["position"]
    if isinstance(m.get("track-offset"), int) and len(m.get("track") or m.get("tracks") or []) == 1:
        return m["track-offset"] + 1
    n = str(t.get("number") or "")
    return int(n) if n.isdigit() else None


def details(rec: dict, release: dict, full: dict | None = None) -> dict:
    """Campos de tag (como os de apply_details) da gravação neste lançamento.
    full = release() do lançamento, para gravadora, código de barras e total de discos. Sem ele
    (o normal: evita um pedido por álbum), faixa, disco, total de faixas, data e tipo vêm do
    lançamento como a busca de gravações o traz; ISRC, se a gravação tiver."""
    full = full or {}
    rg = release.get("release-group") or full.get("release-group") or {}
    artist = _credit(rec.get("artist-credit"))
    disc = track = tracktotal = isrc = None
    for m in full.get("media") or []:  # o lançamento completo diz a posição exata
        t = next((t for t in m.get("tracks") or [] if (t.get("recording") or {}).get("id") == rec.get("id")), None)
        if t:
            disc, track, tracktotal = m.get("position"), _position(m, t), m.get("track-count")
            isrc = next(iter((t.get("recording") or {}).get("isrcs") or []), None)
            break
    if track is None:  # resultado da busca: só a faixa da gravação, no disco dela
        media = release.get("media") or []
        for m in media:
            t = next(iter(m.get("track") or m.get("tracks") or []), None)
            if t:
                disc, track = m.get("position"), _position(m, t)
                tracktotal = m.get("track-count") or (release.get("track-count") if len(media) == 1 else None)
                break
    sec = _secondary(rg.get("secondary-types"))
    rtype = ("compilation" if "compilation" in sec
             else str(rg["primary-type"]).lower() if rg.get("primary-type") else None)
    label = next((li["label"]["name"] for li in full.get("label-info") or []
                  if (li.get("label") or {}).get("name")), None)
    first = next(iter(rec.get("artist-credit") or []), {})
    return {
        "title": rec.get("title"),
        "artist": artist,
        "album": release.get("title") or full.get("title"),
        "albumartist": _credit(full.get("artist-credit") or release.get("artist-credit")) or artist,
        "date": _date(release.get("date") or full.get("date")),
        "tracknumber": _str(track),
        "tracktotal": _str(tracktotal),
        "discnumber": _str(disc),
        "disctotal": _str(len(full["media"])) if full.get("media") else None,
        "releasetype": rtype,
        "isrc": isrc or next(iter(rec.get("isrcs") or []), None),
        "label": label,
        "barcode": full.get("barcode") or None,
        "mb_recording": rec.get("id"),
        "mb_release": release.get("id"),
        "mb_releasegroup": rg.get("id"),
        "mb_artist": (first.get("artist") or {}).get("id"),
    }


def harmonize(hits: dict[int, dict]) -> dict[int, str]:
    """Músicas da mesma pasta (2 ou mais) ficam no grupo de lançamento que aparece em mais delas
    (empate: álbum de estúdio, depois o título) → file_id → grupo preferido."""
    folders: dict[str, list[int]] = {}
    for fid, h in hits.items():
        if h and h.get("_folder") is not None:
            folders.setdefault(h["_folder"], []).append(fid)
    out: dict[int, str] = {}
    for fids in folders.values():
        if len(fids) < 2:
            continue
        count: dict[str, int] = {}
        info: dict[str, dict] = {}
        for fid in fids:
            for g in {g["id"]: g for g in hits[fid].get("releasegroups") or [] if g.get("id")}.values():
                count[g["id"]] = count.get(g["id"], 0) + 1
                info.setdefault(g["id"], g)
        if not count:
            continue
        best = min(count, key=lambda g: (-count[g], *_studio_rank(info[g].get("type"), info[g].get("secondarytypes")),
                                         str(info[g].get("title") or "").lower(), g))
        if count[best] >= 2:
            out.update({fid: best for fid in fids})
    return out


TOLERANCE = 7  # segundos de diferença aceitos entre o arquivo e a faixa do MusicBrainz


def _length_ok(duration: float | None, length) -> bool:
    return not length or not duration or abs(duration - length / 1000) <= TOLERANCE


def _track_of(full: dict, r: dict) -> tuple[dict, dict] | None:
    """(disco, faixa) do lançamento: pela gravação; sem ela, pelo número do disco e da faixa."""
    for m in full.get("media") or []:
        for t in m.get("tracks") or []:
            if r.get("mb_recording") and (t.get("recording") or {}).get("id") == r["mb_recording"]:
                return m, t
    if r.get("mb_recording") or not str(r.get("tracknumber") or "").isdigit():
        return None
    disc = int(r["discnumber"]) if str(r.get("discnumber") or "").isdigit() else 1
    for m in full.get("media") or []:
        if m.get("position") == disc:
            for t in m.get("tracks") or []:
                if _position(m, t) == int(r["tracknumber"]):
                    return m, t
    return None


def _search_track(rel: dict) -> dict:
    """A faixa da gravação num lançamento da busca (a busca traz só ela em media[].track)."""
    for m in rel.get("media") or []:
        t = next(iter(m.get("track") or m.get("tracks") or []), None)
        if t:
            return t
    return {}


PATIENCE = 4  # com mais lotes que isto pela frente vale esperar o MusicBrainz voltar


def _rest(go) -> bool:
    """Espera o fim do descanso do MusicBrainz (limite de uso), respeitando pausar/cancelar."""
    while (left := online._mb_cool[0] - time.monotonic()) > 0:
        if not go():
            return False
        time.sleep(min(left, 1))
    return True


def by_mbid(rows: list[dict], step=lambda n, total: True) -> dict[int, dict]:
    """Como o Picard: com o ID gravado na música não precisa pesquisar pelo nome. As gravações vão
    em lotes de 25 na busca, que já traz todos os lançamentos de cada uma (faixa, disco, data, tipo):
    100 músicas = 4 pedidos, não um por álbum (cada pedido ao MusicBrainz leva 1 a 7 s).
    Só as que têm o álbum mas não a gravação (ou cuja gravação a busca não devolve) consultam o
    lançamento, um pedido por álbum. Só aceita se a duração bate (até 7 s).
    file_id → detalhes (como os de apply_details). step(n, total) → False para parar (pausa/cancelar);
    o que não deu fica para a pesquisa pelo nome."""
    out: dict[int, dict] = {}
    with_rec = [r for r in rows if r.get("mb_recording")]
    by_album = [r for r in rows if not r.get("mb_recording") and r.get("mb_release")]
    # um lote de cada vez: só ele fica na memória (com todas de uma vez, 16 mil músicas passavam de 1,5 GB)
    # e uma falha passageira perde só o lote, não o atalho da biblioteca inteira
    ids = list(dict.fromkeys(r["mb_recording"] for r in with_rec))
    have = _known(ids)
    ids.sort(key=lambda i: i not in have)  # as já guardadas primeiro
    of: dict[str, list[dict]] = {}
    for r in with_rec:
        of.setdefault(r["mb_recording"], []).append(r)
    lots = [ids[s:s + BATCH] for s in range(0, len(ids), BATCH)]
    albums = len({r["mb_release"] for r in by_album})
    strikes = 0
    for n, lot in enumerate(lots):
        if not step(n, len(lots) + albums):
            return out
        try:
            recs = recordings(lot)
            strikes = 0
        except Exception:
            strikes += 1
            if strikes >= 3 or len(lots) - n <= PATIENCE:
                if strikes >= 3:
                    break  # MusicBrainz fora do ar: as que faltam ficam para a pesquisa pelo nome
                continue
            if not _rest(lambda: step(n, len(lots) + albums)):
                return out
            try:  # descansou: o mesmo lote outra vez
                recs = recordings(lot)
                strikes = 0
            except Exception:
                continue
        for r in [r for i in lot for r in of[i]]:
            rec = recs.get(r["mb_recording"])
            if not rec:  # gravação fora da busca: o lançamento gravado na música ainda pode dizer
                if r.get("mb_release"):
                    by_album.append(r)
                continue
            chosen = next((x for x in rec.get("releases") or [] if x.get("id") == r.get("mb_release")), None) or \
                pick_release(rec, prefer_album=r.get("album"), prefer_rg=r.get("mb_releasegroup"))
            if not chosen:
                continue
            t = _search_track(chosen)
            if not _length_ok(r.get("duration"), t.get("length") or rec.get("length")):
                continue
            # como o Picard: o nome da faixa no álbum
            out[r["file_id"]] = details(dict(rec, title=t.get("title") or rec.get("title")), chosen)
    groups: dict[str, list[dict]] = {}
    for r in by_album:
        groups.setdefault(r["mb_release"], []).append(r)
    total = len(lots) + len(groups)
    for n, (rid, items) in enumerate(groups.items(), len(lots)):
        if not step(n, total):
            return out
        try:
            full = release(rid)
        except Exception:
            continue
        for r in items:
            mt = _track_of(full, r) if full else None
            if not mt:  # lançamento apagado ou faixa fora dele
                continue
            t = mt[1]
            rec = dict(t.get("recording") or {})
            rec["title"] = t.get("title") or rec.get("title")
            rec["artist-credit"] = t.get("artist-credit") or rec.get("artist-credit")
            if _length_ok(r.get("duration"), t.get("length") or rec.get("length")):
                out[r["file_id"]] = details(rec, full, full)
    step(total, total)
    return out
