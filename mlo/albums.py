"""Identificação por álbum inteiro (como o Picard): as faixas de um álbum são comparadas com a
lista oficial de um lançamento. Assim todas ficam com o mesmo álbum, ano, artista e números de
faixa, e dá para ver quais faixas estão faltando."""
import json
import re
import sqlite3
from collections import defaultdict
from urllib.parse import quote_plus

from mlo import online
from mlo.analyze import key, primary_artist

FIX_KEYS = ("album", "albumartist", "date", "tracknumber", "discnumber", "tracktotal", "disctotal", "isrc",
            "label", "barcode", "releasetype")
MIN_SHARE = 0.6  # pelo menos 60% das suas faixas precisam estar na lista do álbum


def _tkey(title: str | None) -> str:
    """Título sem complementos: 'Hells Bells (Remastered 2003)' -> 'hells bells'."""
    t = re.sub(r"\s*[\(\[].*?[\)\]]", "", title or "")
    t = re.split(r"\s+[-–]\s+", t)[0]
    return key(t) or key(title)


def _close(a: str, b: str) -> bool:
    return bool(a and b) and (a == b or a.startswith(b) or b.startswith(a))


def groups(conn: sqlite3.Connection, job_id: int) -> dict[str, list[dict]]:
    """Músicas da análise agrupadas por (artista do álbum, álbum)."""
    out: dict[str, list[dict]] = defaultdict(list)
    for r in conn.execute(
            """SELECT p.*, f.duration FROM proposals p JOIN files f ON f.id=p.file_id
               WHERE f.job_id=? AND f.error IS NULL AND p.dup_of IS NULL AND p.album IS NOT NULL""", (job_id,)):
        r = dict(r)
        aa = r["albumartist"] or r["artist"]
        if aa and r["album"]:
            out[f"{key(primary_artist(aa))}|{key(r['album'])}"].append(r)
    return dict(out)


def match_tracks(local: list[dict], tracks: list[dict]) -> dict[int, dict]:
    """{file_id: faixa oficial}. Título parecido; havendo dúvida, a duração mais próxima. Uma faixa
    oficial serve para uma música só."""
    used: set[int] = set()
    out: dict[int, dict] = {}
    for r in sorted(local, key=lambda x: _tkey(x["title"])):
        tk, dur = _tkey(r["title"]), r.get("duration")
        cands = [(i, t) for i, t in enumerate(tracks) if i not in used and _close(tk, _tkey(t["title"]))
                 and (not dur or not t.get("duration") or abs(dur - t["duration"]) <= 8)]
        if not cands:
            continue
        i, t = min(cands, key=lambda c: (_tkey(c[1]["title"]) != tk,
                                         abs((dur or 0) - (c[1].get("duration") or 0)) if dur else 0))
        used.add(i)
        out[r["file_id"]] = t
    return out


def _deezer_candidates(artist: str, album: str) -> list[dict]:
    out = []
    for a in online.deezer_get("search/album", {"q": f"{artist} {album}", "limit": 6}).get("data", []):
        out.append({"source": "deezer", "id": str(a["id"]), "title": a.get("title"),
                    "artist": (a.get("artist") or {}).get("name"), "nb_tracks": a.get("nb_tracks"),
                    "link": a.get("link"), "cover": a.get("cover_xl") or a.get("cover_big")})
    return out


def _deezer_tracks(album_id: str) -> list[dict]:
    d = online.deezer_get(f"album/{album_id}/tracks", {"limit": 300})
    return [{"title": t.get("title"), "duration": t.get("duration"), "tracknumber": t.get("track_position"),
             "discnumber": t.get("disk_number") or 1, "isrc": t.get("isrc"), "link": t.get("link"),
             "artist": (t.get("artist") or {}).get("name")} for t in d.get("data", [])]


def _itunes_candidates(artist: str, album: str) -> list[dict]:
    d = online.itunes_get("search", {"term": f"{artist} {album}", "entity": "album", "limit": 4, "country": online.COUNTRY})
    return [{"source": "itunes", "id": str(a["collectionId"]), "title": a.get("collectionName"),
             "artist": a.get("artistName"), "nb_tracks": a.get("trackCount"), "link": a.get("collectionViewUrl"),
             "cover": (a.get("artworkUrl100") or "").replace("100x100", "600x600") or None,
             "date": (a.get("releaseDate") or "")[:4] or None, "genre": a.get("primaryGenreName")}
            for a in d.get("results", []) if a.get("collectionId")]


def _itunes_tracks(album_id: str) -> list[dict]:
    res = online.itunes_get("lookup", {"id": album_id, "entity": "song", "country": online.COUNTRY}).get("results", [])
    return [{"title": t.get("trackName"), "duration": round(t["trackTimeMillis"] / 1000) if t.get("trackTimeMillis")
             else None, "tracknumber": t.get("trackNumber"), "discnumber": t.get("discNumber") or 1,
             "isrc": None, "link": t.get("trackViewUrl"), "artist": t.get("artistName")}
            for t in res if t.get("wrapperType") == "track"]


def find_album(local: list[dict]) -> dict | None:
    """Só rede (roda em paralelo). Procura o lançamento que mais combina com as faixas que você tem:
    Deezer primeiro, iTunes se o Deezer não achar."""
    r0 = local[0]
    artist = primary_artist(r0["albumartist"] or r0["artist"]) or ""
    album = re.sub(r"\s*[\(\[].*?[\)\]]", "", r0["album"]).strip() or r0["album"]
    best, failed = None, []
    for cands_fn, tracks_fn in ((_deezer_candidates, _deezer_tracks), (_itunes_candidates, _itunes_tracks)):
        try:
            cands = cands_fn(artist, album)
        except Exception as e:
            failed.append(type(e).__name__)
            continue
        for c in cands:
            if not (_close(key(primary_artist(c["artist"])), key(artist))
                    or key(artist) in key(c["artist"]) or key(c["artist"]) in key(artist)):
                continue
            if not _close(_tkey(c["title"]), _tkey(album)):
                continue
            try:
                tracks = tracks_fn(c["id"])
            except Exception as e:
                failed.append(type(e).__name__)
                continue
            if not tracks:
                continue
            m = match_tracks(local, tracks)
            share = len(m) / len(local)
            # prefere quem casa mais faixas; empate: o tamanho mais parecido com o seu álbum
            score = (share, -abs(len(tracks) - len(local)))
            if share >= MIN_SHARE and (best is None or score > best["score"]):
                best = {"score": score, "album": c, "tracks": tracks, "matches": m}
        if best:
            break
    if not best:
        if failed:  # não achar é diferente de não conseguir pesquisar
            raise online.SearchError("não foi possível pesquisar o álbum: " + ", ".join(sorted(set(failed))))
        return None
    a = best["album"]
    if a["source"] == "deezer":  # detalhes do álbum: ano, gravadora, gênero, código de barras
        try:
            d = online.deezer_album(a["id"])
            g = ((d.get("genres") or {}).get("data") or [{}])[0].get("name")
            a.update(date=(d.get("release_date") or "")[:4] or None, label=d.get("label") or None,
                     barcode=d.get("upc") or None, genre=g,
                     releasetype=online.RELEASE_TYPES.get(d.get("record_type"), d.get("record_type")),
                     artist=(d.get("artist") or {}).get("name") or a["artist"])
        except Exception:
            pass
    return best


def buy_links(artist: str, title: str) -> list[tuple[str, str]]:
    q = quote_plus(f"{artist} {title}")
    return [("Qobuz", f"https://www.qobuz.com/br-pt/search?q={q}"),
            ("Bandcamp", f"https://bandcamp.com/search?q={q}"),
            ("Apple Music", f"https://music.apple.com/br/search?term={q}"),
            ("Amazon", f"https://www.amazon.com.br/s?k={q}&i=digital-music")]


def apply(conn: sqlite3.Connection, job_id: int, akey: str, local: list[dict], res: dict | None) -> int:
    """Grava o resultado (uma thread só). Devolve quantas músicas foram atualizadas."""
    if not res:
        conn.execute("""INSERT OR REPLACE INTO albums(job_id,akey,title,artist,local,matched,missing)
                        VALUES(?,?,?,?,?,0,'[]')""",
                     (job_id, akey, local[0]["album"], local[0]["albumartist"] or local[0]["artist"], len(local)))
        return 0
    a, tracks, m = res["album"], res["tracks"], res["matches"]
    src_name = online.SOURCES.get(a["source"], a["source"])
    discs = max((t["discnumber"] or 1) for t in tracks)
    per_disc = defaultdict(int)
    for t in tracks:
        per_disc[t["discnumber"] or 1] += 1
    note = f"Álbum identificado no {src_name} ({len(m)} de {len(tracks)} faixas)"
    n = 0
    for r in local:
        t = m.get(r["file_id"])
        issues = [i for i in json.loads(r["issues"]) if not i.startswith(("Álbum identificado", "Fora da lista"))]
        if r["edited"]:
            continue
        if not t:
            issues.append(f"Fora da lista oficial do álbum ({src_name})")
            conn.execute("UPDATE proposals SET issues=? WHERE file_id=?",
                         (json.dumps(issues, ensure_ascii=False), r["file_id"]))
            continue
        issues = [i for i in issues if not i.startswith(("Sem álbum", "Sem número de faixa", "Álbum diferente",
                                                         "Grafia do álbum"))]
        issues.append(note)
        disc = t["discnumber"] or 1
        vals = {
            "album": a["title"], "albumartist": a.get("artist") or r["albumartist"],
            "date": a.get("date") or r["date"], "tracknumber": str(t["tracknumber"]) if t.get("tracknumber")
            else r["tracknumber"], "discnumber": str(disc) if discs > 1 else r["discnumber"],
            "tracktotal": str(per_disc[disc]), "disctotal": str(discs) if discs > 1 else r.get("disctotal"),
            "isrc": t.get("isrc") or r.get("isrc"), "label": a.get("label") or r.get("label"),
            "barcode": a.get("barcode") or r.get("barcode"), "releasetype": a.get("releasetype") or r.get("releasetype"),
            "genre": r["genre"] or a.get("genre"), "cover": r.get("cover") or a.get("cover"),
            "title": r["title"] or t["title"],
        }
        conn.execute(
            f"UPDATE proposals SET {', '.join(f'{k}=?' for k in vals)}, album_fix=?, issues=?, confidence=MAX(confidence, 95), "
            "source=CASE WHEN source='local' THEN ? ELSE source END WHERE file_id=?",
            (*vals.values(), json.dumps({k: vals[k] for k in FIX_KEYS}, ensure_ascii=False),
             json.dumps(issues, ensure_ascii=False), a["source"], r["file_id"]))
        n += 1
    matched = {id(t) for t in m.values()}
    missing = [{"title": t["title"], "tracknumber": t.get("tracknumber"), "discnumber": t.get("discnumber"),
                "duration": t.get("duration"), "link": t.get("link")} for t in tracks if id(t) not in matched]
    conn.execute(
        """INSERT OR REPLACE INTO albums(job_id,akey,source,ext_id,title,artist,date,cover,link,nb_tracks,matched,
           local,missing) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (job_id, akey, a["source"], a["id"], a["title"], a.get("artist"), a.get("date"), a.get("cover"),
         a.get("link"), len(tracks), len(m), len(local), json.dumps(missing, ensure_ascii=False)))
    return n
