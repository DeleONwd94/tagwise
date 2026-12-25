"""Motor de evidências local: compara tags × nome do arquivo × pasta e propõe metadados."""
import json
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path, PureWindowsPath

from mlo.i18n import tr
from mlo.tags import EXTRA_KEYS, MBID_KEYS, TAG_KEYS

UNKNOWN = {"unknown album", "unknown", "desconhecido", "album desconhecido", "unknown artist",
           "artista desconhecido", "untitled", "sem titulo", "sin titulo", "album desconocido", "artista desconocido", "pista", "faixa", "track", "various", "<unknown>"}
QUALITY = {".flac": 6, ".wav": 5, ".aiff": 5, ".aif": 5, ".ape": 5, ".wv": 5, ".m4a": 4, ".ogg": 3,
           ".opus": 3, ".mp3": 2, ".aac": 2, ".wma": 1}
FEAT_RE = re.compile(r"\s*(?:\(|\[)?\s*\b(?:feat\.?|ft\.?|featuring|part\.?|participação)\s.*$", re.I)


def clean(s: str | None) -> str | None:
    if s is None:
        return None
    s = unicodedata.normalize("NFC", s).replace("_", " ").replace(" ", " ")
    s = re.sub(r"\s+", " ", s).strip()
    # tira o traço solto das pontas, mas não o ponto ("T.N.T.", "...Baby") nem títulos como "- - -"
    if not re.match(r"-\s*-", s):
        s = s.strip(" -")
    return s or None


def key(s: str | None) -> str:
    """Chave agressiva para comparar grafias diferentes do mesmo nome."""
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", s.casefold())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.replace("&", " e ").replace(" and ", " e ")
    words = re.sub(r"[\W_]+", " ", s).strip()
    # nome só de símbolos ("=", "÷", "– – –"): sem isto a chave era vazia e álbuns diferentes se misturavam
    return words or re.sub(r"\s+", "", s)


def is_unknown(s: str | None) -> bool:
    return not s or key(s) in UNKNOWN


def primary_artist(s: str | None) -> str | None:
    if not s:
        return None
    return clean(FEAT_RE.sub("", s)) or s


TITLE_FEAT_RE = re.compile(
    r"\s*[\(\[]?\s*\b(?:feat\.?|ft\.|featuring|part\.|participação)\s+(?!\d)([^\)\]]+)[\)\]]?", re.I)
JOIN_WORDS = {"feat", "ft", "featuring", "part", "participacao", "with", "com", "e", "and", "x", "vs"}


def song_key(artist: str | None, title: str | None) -> tuple:
    """Chave para achar duplicatas: os mesmos artistas (incluindo convidados, escritos de qualquer jeito)
    e o mesmo título. 'A ft. B' = 'A & B'; mas 'A' sozinho é outra versão."""
    guests = " ".join(TITLE_FEAT_RE.findall(title or ""))
    base = TITLE_FEAT_RE.sub("", title or "") or title
    words = set(key(f"{artist or ''} {guests}").split())
    return frozenset(words - JOIN_WORDS or words), key(base)


def same_recording(a: bytes | None, b: bytes | None) -> bool:
    """Impressões digitais do som (inteiras, alinhadas no início) da mesma gravação?
    Mesma gravação fica entre 0,02 e 0,10 de diferença; outra música, acima de 0,40."""
    import numpy as np
    if not a or not b:
        return False
    x, y = np.frombuffer(a, np.uint32), np.frombuffer(b, np.uint32)
    n = min(len(x), len(y), 2000)
    if n < 60 or len(np.unique(x[:n])) < 20:
        return False
    d = np.bitwise_xor(x[:n], y[:n])
    bits = sum(int(np.unpackbits(((d >> s) & 0xFF).astype(np.uint8)).sum()) for s in (0, 8, 16, 24))
    return bits / (32 * n) <= 0.15


VERSION_WORDS = {"remix", "mix", "instrumental", "acoustic", "acustico", "acustica", "live", "vivo", "edit",
                 "radio", "extended", "version", "versao", "dub", "cappella", "acapella", "demo", "remaster",
                 "remastered", "remasterizado", "unplugged", "orchestral", "orquestra", "karaoke", "playback",
                 "sped", "slowed", "reprise", "interlude", "intro", "outro"}


def version_tags(title: str | None) -> frozenset:
    """Palavras de versão no título ('remix', 'ao vivo', 'instrumental'...): a mesma música em outra
    versão começa igual e engana a impressão digital ('Sapphire' x 'Sapphire (remix)')."""
    return frozenset(w for w in key(title).split() if w in VERSION_WORDS)


ORGANIZED_NAME = re.compile(r"^\d+(-\d+)? - ")


def keeper(items: list[dict]) -> dict:
    """Qual versão fica: melhor formato e maior arquivo; entre versões praticamente iguais (mesmo
    formato, tamanho até 3% menor), a que já tem o nome organizado ('01 - Título', sem '(2)')."""
    top = max(items, key=lambda i: (QUALITY.get(i["ext"] or "", 0), i["size"] or 0))
    near = [i for i in items if i["ext"] == top["ext"] and (i["size"] or 0) >= 0.97 * (top["size"] or 0)]

    def name_score(i):
        stem = PureWindowsPath(i["path"]).stem
        return (bool(ORGANIZED_NAME.match(stem)), not re.search(r" \(\d+\)$", stem), i["size"] or 0)
    return max(near, key=name_score)


def strip_double_ext(name: str) -> str:
    stem = name
    while True:
        p = PureWindowsPath(stem)
        if p.suffix.lower() in QUALITY:
            stem = p.stem
        else:
            return stem


def parse_filename(name: str) -> dict:
    """'01 Ed Sheeran - Sing.flac' -> {track: '1', artist: 'Ed Sheeran', title: 'Sing'}"""
    stem = clean(strip_double_ext(name)) or ""
    out = {"track": None, "artist": None, "title": None}
    m = re.match(r"^(?:CD\s?\d+\s*[-.]?\s*)?(\d{1,3})(?:\s*[-._)]\s*|\s+)(.+)$", stem, re.I)
    if m:
        out["track"] = str(int(m.group(1)))
        stem = m.group(2)
    parts = [p.strip() for p in re.split(r"\s+[-–—]\s+", stem) if p.strip()]
    if len(parts) >= 2:
        if re.fullmatch(r"\d{1,3}", parts[0]) and not out["track"]:
            out["track"] = str(int(parts.pop(0)))
        if len(parts) >= 2:
            out["artist"] = clean(parts[0])
            out["title"] = clean(" - ".join(parts[1:]))
        else:
            out["title"] = clean(parts[0])
    else:
        out["title"] = clean(stem)
    return out


VERSION_RE = re.compile(r"^(?:ao vivo|en vivo|en directo|live|ac[uú]stic[oa]|acoustic|remix|playback|vers[aã]o|version|instrumental|"
                        r"karaok[eê]|remaster(?:ed|izado)?|unplugged|demo|b[oô]nus)\b", re.I)
GENERIC = {"va", "varios artistas", "various artists", "musica", "musicas", "music", "downloads", "cd", "coletanea"}


# pastas de passagem: o nome delas não é um álbum (nem vira artista)
GENERIC_FOLDERS = frozenset({"entrada", "_mover", "mover", "downloads", "download", "nova pasta", "new folder",
                             "musicas", "músicas", "music", "temp", "tmp", "_revisar", "a cego entrada"})
_GENERIC_RE = re.compile(r"^(a|b)[ _]cego[ _]entrada$")


def is_generic_folder(name: str | None) -> bool:
    n = (name or "").strip().casefold()
    return n in GENERIC_FOLDERS or bool(_GENERIC_RE.match(n)) or n.strip("_ ") in GENERIC_FOLDERS


def as_artist(s: str | None) -> str | None:
    """O texto serve como nome de artista? (não é número, ano, versão nem nome genérico)"""
    s = clean(s)
    if not s or is_unknown(s) or key(s) in GENERIC or VERSION_RE.match(s):
        return None
    if re.fullmatch(r"(?:(?:cd|dvd|dis[ck]o?|vol\.?|volume)\s*\d+|(?:19|20)\d{2})", s, re.I):
        return None
    return s


def split_parts(s: str | None) -> list[str]:
    return [p for p in (clean(x) for x in re.split(r"\s+[-–—]\s+", s or "")) if p]


def lead_artist(s: str | None) -> str | None:
    """O primeiro nome: 'Luan Pereira, Gustavo Mioto' -> 'Luan Pereira'"""
    return clean(re.split(r",|\s&\s", primary_artist(s) or "")[0])


def _general_dirs(roots: str | None) -> set[str]:
    """Pastas escolhidas pelo usuário e as que ficam acima delas: são gerais, não dizem o artista."""
    out = set()
    for r in json.loads(roots or "[]"):
        p = Path(r)
        out.update(str(x).casefold() for x in (p, *p.parents))
    return out


def read_names(rows: list[dict], general: set[str]) -> None:
    """Para arquivos sem artista na tag, descobre quem é artista e quem é título pelo nome do arquivo e da pasta.
    Nem todo arquivo é 'Artista - Título': há 'Título - Artista' e 'Título - Ao Vivo em X'."""
    known = defaultdict(Counter)  # artistas das tags e nomes repetidos nos arquivos
    todo = defaultdict(list)
    for r in rows:
        for a in {r["albumartist"], primary_artist(r["artist"])}:
            if as_artist(a):
                known[key(a)][a] += 1
        if is_unknown(r["artist"]):
            fn = r["fn"]
            r["parts"] = ([fn["artist"]] if fn["artist"] else []) + split_parts(fn["title"])
            todo[r["dir"]].append(r)
    for items in todo.values():  # o que se repete nos arquivos da pasta é o artista, não o título
        n = Counter(k for r in items if len(r["parts"]) > 1 for k in {key(p) for p in r["parts"]})
        for r in items:
            for p in r["parts"]:
                if n[key(p)] >= 2 and n[key(p)] * 2 >= len(items) and as_artist(p):
                    known[key(p)][p] += 1

    feats = defaultdict(set)  # 'X ft. A - Música 1' e 'X ft. B - Música 2': X é artista
    for items in todo.values():
        for r in items:
            first = r["parts"][0] if len(r["parts"]) > 1 else None
            if first and primary_artist(first) != first and not VERSION_RE.match(r["parts"][1]):
                feats[primary_artist(first)].add(key(r["parts"][1]))
    for a, songs in feats.items():
        if len(songs) >= 2 and as_artist(a):
            known[key(a)][a] += len(songs)

    def is_known(p: str) -> bool:
        return bool(as_artist(p)) and (key(primary_artist(p)) in known or key(lead_artist(p)) in known)

    for d, items in todo.items():
        # a pasta escolhida só é "geral" se houver outras dentro; escolhida direto, pode ser a do álbum
        usable = d.casefold() not in general or len({r["dir"] for r in rows}) == 1
        folder = split_parts(items[0]["folder"]["album"]) if usable else []
        f_artist = f_album = None
        if len(folder) >= 2:
            # 'Artista - Álbum', a não ser que só a última parte seja um artista conhecido
            last = key(folder[-1]) in known and key(folder[0]) not in known
            f_artist = as_artist(folder[-1] if last else folder[0])
            f_album = " - ".join(folder[:-1] if last else folder[1:])
        elif folder and key(folder[0]) in known:
            f_artist = as_artist(folder[0])
        for r in items:
            parts = list(r["parts"])
            extra = []
            while len(parts) > 1 and VERSION_RE.match(parts[-1]):
                extra.insert(0, parts.pop())
            artist = None
            if len(parts) > 1:
                # mais de uma parte conhecida: a da pasta, senão a mais comum (uma tag errada não manda)
                i = max((i for i, p in enumerate(parts) if is_known(p)), default=None, key=lambda i: (
                    bool(f_artist) and key(primary_artist(parts[i])) == key(f_artist),
                    sum(known.get(key(primary_artist(parts[i])), {}).values()), -i))
                if i is None and f_artist:  # pasta 'A e B - X' e arquivo 'A ft. B - X' também batem
                    i = next((i for i, p in enumerate(parts) if as_artist(p) and
                              f"{key(f_artist)} ".startswith(key(primary_artist(p)) + " ")), None)
                if i is None and key(parts[0]) == key(r["title"]):  # a tag de título diz qual parte é o título
                    i = len(parts) - 1
                if i is None and not f_artist:
                    i = 0
                if i is not None:
                    artist = as_artist(parts[i])
                    if artist:
                        parts.pop(i)
            from_folder = not artist and bool(f_artist)
            artist = artist or f_artist
            title = " - ".join(parts)
            m = TITLE_FEAT_RE.search(title)
            if artist and m and clean(title[:m.start()]):
                rest = clean(title[m.end():])
                title = clean(title[:m.start()]) + (f" {rest}" if rest else "")
                if primary_artist(artist) == artist:
                    artist = f"{artist} feat. {clean(m.group(1))}"
            title += "".join(f" ({x})" for x in extra)
            base = primary_artist(artist)
            # a pasta costuma vir sem acento ("Ze"): usa a grafia mais comum da biblioteca
            if base and key(base) in known:
                artist = artist.replace(base, _best_spelling(known[key(base)]), 1)
            r["fn"].update(artist=artist, title=clean(title))
            r["from_folder"], r["split"] = from_folder, len(r["parts"]) > 1
            if f_album and base and key(base) == key(f_artist):
                r["folder"]["album"] = clean(f_album)


JUNK_RE = re.compile(r"[\s_-]*\b\d{2}(?:[-.,]\d)?k(?:hz)?@\d{2}\b", re.I)  # sobra de estúdio: '_44-1k@24'


def clean_title(title: str | None, artist: str | None) -> str | None:
    """Tira número de faixa e nome do artista grudados no título ('01 - X - Artista' -> 'X')."""
    t = clean(JUNK_RE.sub("", clean(title) or ""))
    if not t:
        return clean(title)
    t = re.sub(r"^\d{1,3}\s*[-.)]\s*", "", t)
    a = key(artist)
    if a:
        parts = [p for p in re.split(r"\s+[-–—]\s+", t) if p]
        if len(parts) >= 2 and key(parts[-1]) == a:
            t = " - ".join(parts[:-1])
        elif len(parts) >= 2 and key(parts[0]) == a:
            t = " - ".join(parts[1:])
    return clean(t) or clean(title)


def parse_folder(name: str) -> dict:
    """'2014 - x (Deluxe)' / 'x (2014)' -> {album, year}"""
    s = clean(name) or ""
    year = None
    m = re.search(r"[\(\[]\s*((?:19|20)\d{2})\s*[\)\]]", s)
    if m:
        year, s = m.group(1), clean(s.replace(m.group(0), ""))
    else:
        m = re.match(r"^((?:19|20)\d{2})\s*[-–.]\s*(.+)$", s)
        if m:
            year, s = m.group(1), m.group(2)
    s = re.sub(r"\s*[\[\(](?:flac|mp3|320|v0|web|cd|24bit|16bit)[^\]\)]*[\]\)]", "", s or "", flags=re.I)
    return {"album": clean(s), "year": year}


def num(s: str | None) -> str | None:
    if not s:
        return None
    m = re.match(r"\s*(\d+)", str(s))
    return str(int(m.group(1))) if m else None


def year(s: str | None) -> str | None:
    if not s:
        return None
    m = re.search(r"(19|20)\d{2}", str(s))
    return m.group(0) if m else None


def _majority(values: list[str | None]) -> tuple[str | None, float]:
    vals = [v for v in values if v]
    if not vals:
        return None, 0.0
    by_key = defaultdict(list)
    for v in vals:
        by_key[key(v)].append(v)
    best = max(by_key.values(), key=len)
    spelling = Counter(best).most_common(1)[0][0]
    return spelling, len(best) / len(values)


def _best_spelling(variants: Counter) -> str:
    # mais frequente; empate -> a que tem mais pontuação/acentos (geralmente a oficial)
    return max(variants, key=lambda v: (variants[v], len(v), v))


KEEP_COLS = ("cover", "lyrics", "online_status", "online_job", "album_fix", "lyrics_status")
SOUND_NOTE = "Mesmo som de"  # crosscheck: outra música da biblioteca tem este som e outro nome
KEEP_NOTES = ("Confirmado", "Álbum identificado", "Fora da lista", "Pelo som", "Online diz", "Som ", "Nome bate", SOUND_NOTE)
ALBUM_NOTES = ("Sem álbum", "Sem número de faixa", "Álbum diferente", "Grafia do álbum")


def analyze_job(conn: sqlite3.Connection, job_id: int) -> int:
    if not conn.in_transaction:  # nenhuma outra tarefa grava no meio (o resultado dela se perderia)
        conn.execute("BEGIN IMMEDIATE")
    rows = [dict(r) for r in conn.execute(
        """SELECT f.id, f.path, f.ext, f.size, f.duration, f.error, f.sound, f.fresh, f.gone, t.*
           FROM files f LEFT JOIN tags_original t ON t.file_id=f.id WHERE f.job_id=?""", (job_id,))]
    # o que já se sabia (capa, letra, pesquisa online, álbum identificado) continua valendo ao reanalisar
    before = {r["file_id"]: dict(r) for r in conn.execute(
        "SELECT p.* FROM proposals p JOIN files f ON f.id=p.file_id WHERE f.job_id=?", (job_id,))}
    edited = {i for i, r in before.items() if r["edited"]}

    for r in rows:
        p = Path(r["path"])
        r["fn"] = parse_filename(p.name)
        r["folder"] = parse_folder(p.parent.name)
        r["dir"] = str(p.parent)
        r["parent_folder"] = clean(p.parent.parent.name)
        for k in TAG_KEYS + EXTRA_KEYS:
            r[k] = None if r.get("fresh") else clean(r.get(k))  # "limpar e buscar de novo": só o nome e a pasta valem
        if r.get("fresh"):
            for k in MBID_KEYS:
                r[k] = None

    job = conn.execute("SELECT roots FROM jobs WHERE id=?", (job_id,)).fetchone()
    general = _general_dirs(job["roots"] if job else None)
    read_names(rows, general)
    dirs = {r["dir"] for r in rows}

    def parent_artist(r: dict) -> str | None:
        """A pasta de cima só diz o artista se não for a pasta geral escolhida pelo usuário."""
        return None if str(Path(r["dir"]).parent).casefold() in general else as_artist(r["parent_folder"])

    def general_dir(d: str) -> bool:
        """Músicas soltas na pasta geral (que tem outras pastas dentro): o nome dela não é um álbum."""
        return d.casefold() in general and len(dirs) > 1

    by_dir = defaultdict(list)
    for r in rows:
        by_dir[r["dir"]].append(r)

    # coerência por pasta
    dir_info = {}
    for d, items in by_dir.items():
        alb, alb_share = _majority([None if is_unknown(i["album"]) else i["album"] for i in items])
        aa, aa_share = _majority([i["albumartist"] or primary_artist(i["artist"] or i["fn"]["artist"])
                                  for i in items])
        yr, _ = _majority([year(i["date"]) for i in items])
        dir_info[d] = {"album": alb, "album_share": alb_share, "albumartist": aa,
                       "aa_share": aa_share, "year": yr, "count": len(items)}
        # todas com o mesmo número na tag ('1' em 17 faixas): vale o número do nome do arquivo
        tn = {num(i["tracknumber"]) for i in items}
        dir_info[d]["bad_track"] = len(items) > 2 and len(tn) == 1 and len({i["fn"]["track"] for i in items}) > 2

    # grafias diferentes do mesmo álbum na biblioteca inteira
    spellings = defaultdict(Counter)
    for r in rows:
        if not is_unknown(r["album"]):
            spellings[key(r["album"])][r["album"]] += 1
    canon = {k: _best_spelling(c) for k, c in spellings.items()}

    props = {}
    for r in rows:
        issues = []
        di = dir_info[r["dir"]]
        fn, fo = r["fn"], r["folder"]
        if r["error"]:
            props[r["id"]] = dict(dict.fromkeys(TAG_KEYS), issues=["Arquivo ilegível: " + r["error"]],
                                  confidence=0)
            continue
        if re.search(r"\.\w{2,4}\.\w{2,4}$", Path(r["path"]).name) and \
                PureWindowsPath(PureWindowsPath(r["path"]).stem).suffix.lower() in QUALITY:
            issues.append("Extensão duplicada no nome do arquivo")

        guessed = set()  # sem tag: o valor é um chute (nome do arquivo/pasta) e cede ao que foi achado online
        artist = r["artist"] if not is_unknown(r["artist"]) else None
        if not artist:
            guessed.add("artist")
            artist = fn["artist"] or di["albumartist"] or parent_artist(r)
            issues.append("Sem artista na tag" + (" (usado o nome da pasta)" if r.get("from_folder") else ""))

        stem_key = key(strip_double_ext(Path(r["path"]).name))
        title = clean_title(r["title"], artist) if not is_unknown(r["title"]) else None
        if title and r.get("split") and not r["album"] and fn["title"]:
            # tags incompletas (sem artista nem álbum): o nome do arquivo é mais confiável que o título
            if key(title) != key(fn["title"]):
                issues.append("Título da tag diferente do nome do arquivo")
                title = fn["title"]
        elif not title:
            guessed.add("title")
            title = fn["title"] if r.get("split") else clean_title(strip_double_ext(Path(r["path"]).name), artist)
            issues.append("Sem título na tag (usado o nome do arquivo)")
        else:
            if title != r["title"]:
                issues.append("Título limpo (número/artista removidos)")
            if re.search(r"[╠╔╗┬├ÃÂ]", Path(r["path"]).name):
                issues.append("Nome do arquivo com acentos quebrados (será corrigido)")
            elif key(title) not in stem_key and stem_key not in key(title):
                issues.append("Título da tag diferente do nome do arquivo")

        album = r["album"] if not is_unknown(r["album"]) else None
        if not album:
            guessed.add("album")
            album = di["album"] if di["album_share"] >= 0.5 else None
            if not album and di["count"] > 1 and not general_dir(r["dir"]) \
                    and not is_generic_folder(Path(r["dir"]).name):
                album = fo["album"]
            issues.append("Sem álbum na tag" if album else "Sem álbum (vai para Singles)")
        elif di["album"] and key(album) != key(di["album"]) and di["album_share"] >= 0.6:
            issues.append(f"Álbum diferente das outras faixas da pasta (“{di['album']}”)")
            album = di["album"]
        if album and canon.get(key(album)) and canon[key(album)] != album:
            issues.append(f"Grafia do álbum unificada para “{canon[key(album)]}”")
            album = canon[key(album)]

        albumartist = r["albumartist"]
        if not albumartist:
            guessed.add("albumartist")
            # o artista da pasta só vale para o mesmo álbum: numa pasta misturada, cada álbum fica com o seu
            other_album = album and di["album"] and key(album) != key(di["album"])
            if di["count"] > 1 and di["aa_share"] >= 0.5 and not other_album:
                albumartist = di["albumartist"]
            elif di["count"] > 3 and di["aa_share"] < 0.5 and album:
                albumartist = tr("Vários Artistas")
            else:
                albumartist = primary_artist(artist)

        track = (None if di["bad_track"] else num(r["tracknumber"])) or fn["track"] or num(r["tracknumber"])
        if not track and album:
            issues.append("Sem número de faixa")
        yr = year(r["date"]) or di["year"] or fo["year"]

        minor = ("Grafia", "Título limpo", "Sem número", "Extensão", "Nome do arquivo com acentos")
        conf = max(5, 100 - sum(4 if i.startswith(minor) else 15 for i in issues))
        props[r["id"]] = {"title": title, "artist": artist, "album": album, "albumartist": albumartist,
                          "date": yr, "tracknumber": track, "discnumber": num(r["discnumber"]),
                          "genre": r["genre"], "issues": issues, "confidence": conf, "guessed": guessed,
                          **{k: r.get(k) for k in EXTRA_KEYS + MBID_KEYS}}

    for fid, old in before.items():
        pr = props.get(fid)
        if not pr or not pr["confidence"]:
            continue
        if fid in edited:  # o que você editou vale também para achar duplicatas
            pr.update({k: old[k] for k in ("title", "artist", "album")})
            continue
        notes = [i for i in json.loads(old["issues"] or "[]") if i.startswith(KEEP_NOTES)]
        if old["source"] != "local":  # achado online: completa só o que a análise local não souber
            for k in TAG_KEYS + EXTRA_KEYS + MBID_KEYS:
                pr[k] = old[k] if old[k] and k in pr.get("guessed", ()) else (pr.get(k) or old[k])
            pr["issues"] = [i for i in pr["issues"] if not i.startswith("Sem ")]
            pr["confidence"] = max(pr["confidence"], old["confidence"])
        if old["album_fix"]:  # álbum identificado: vale a lista oficial
            pr.update({k: v for k, v in json.loads(old["album_fix"]).items() if v and k in pr})
            pr["issues"] = [i for i in pr["issues"] if not i.startswith(ALBUM_NOTES)]
            pr["confidence"] = max(pr["confidence"], 95)
        pr["issues"] = pr["issues"] + notes
        if old["online_status"] == "unsure" or any(i.startswith(SOUND_NOTE) for i in notes):
            pr["confidence"] = min(pr["confidence"], 60)

    # duplicadas: mesmo artista + título, mesmo álbum (ou sem álbum) e duração parecida; mantém a melhor
    # qualidade. A mesma faixa num álbum e numa coletânea/trilha NÃO é duplicata: pular deixava o álbum
    # original incompleto (teste real: 599 de 712 "duplicatas" eram de outro álbum).
    def same_album(a, b):
        ka, kb = key(props[a["id"]].get("album")), key(props[b["id"]].get("album"))
        return not ka or not kb or ka == kb

    groups = defaultdict(list)
    for r in rows:
        pr = props[r["id"]]
        if pr.get("title") and not r["error"] and not r.get("gone"):  # descartada/apagada não entra na conta
            groups[song_key(pr["artist"], pr["title"])].append(r)
    # a mesma gravação (impressão digital do som) no mesmo álbum também é duplicata, mesmo com título
    # um pouco diferente (cada pesquisa online pode trazer uma grafia)
    parent: dict[int, int] = {}  # junta pares em grupos (A=B e B=C: os três são a mesma música)

    def find(x):
        while parent.get(x, x) != x:
            x = parent[x]
        return x

    def link(a, b):
        parent[find(b["id"])] = find(a["id"])

    for items in groups.values():
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                if abs((a["duration"] or 0) - (b["duration"] or 0)) <= 3 and same_album(a, b):
                    link(a, b)
    by_album = defaultdict(list)
    for r in rows:
        k = key(props[r["id"]].get("album"))
        if r.get("sound") and k and not r["error"] and not r.get("gone"):
            by_album[(key(props[r["id"]].get("albumartist")), k)].append(r)
    for items in by_album.values():
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                if abs((a["duration"] or 0) - (b["duration"] or 0)) <= 2 and                         version_tags(props[a["id"]].get("title")) == version_tags(props[b["id"]].get("title")) and                         same_recording(a["sound"], b["sound"]):
                    link(a, b)
    roots_ = set(parent.values())
    clusters = defaultdict(list)
    for r in rows:
        if r["id"] in parent or r["id"] in roots_:
            clusters[find(r["id"])].append(r)
    dup_of = {}
    for items in clusters.values():
        best = keeper(items)
        for b in items:
            if b is not best:
                dup_of[b["id"]] = best["id"]

    with conn:
        for fid, pr in props.items():
            if fid in edited:
                conn.execute("UPDATE proposals SET dup_of=? WHERE file_id=?", (dup_of.get(fid), fid))
                continue
            issues = list(pr["issues"])
            if fid in dup_of:
                issues.append("Possível duplicata")
            keys = TAG_KEYS + EXTRA_KEYS + MBID_KEYS
            old = before.get(fid) or {}
            source = (old.get("source") or "local") if pr["confidence"] else "local"
            conn.execute(
                f"""INSERT OR REPLACE INTO proposals(file_id,{','.join(keys)},issues,confidence,dup_of,source,edited,
                    cover,lyrics,online_status,online_job,album_fix,lyrics_status)
                    VALUES(?,{','.join('?' * len(keys))},?,?,?,?,0,?,?,?,?,?,?)""",
                (fid, *(pr.get(k) for k in keys), json.dumps(issues, ensure_ascii=False),
                 pr["confidence"], dup_of.get(fid), source, *(old.get(k) for k in KEEP_COLS)))
    return len(props)
