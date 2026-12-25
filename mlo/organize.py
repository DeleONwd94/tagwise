"""Planejamento e execução da organização em pastas (cópia segura ou mover, com desfazer)."""
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
import unicodedata
from collections import Counter
from datetime import datetime
from pathlib import Path

import mutagen
from mutagen._vorbis import VCommentDict

from mlo.i18n import tr
from mlo import covers

from mlo.analyze import is_unknown
from mlo.tags import EXTRA_ID3, EXTRA_KEYS, MBID_KEYS, MBID_NAMES, _split_total, year_of

PATTERNS = {
    "artist_album": ("Artista / Álbum / 01 - Título", "{albumartist}/{album}/{track} - {title}"),
    "artist_year_album": ("Artista / Ano - Álbum / 01 - Título", "{albumartist}/{year} - {album}/{track} - {title}"),
    "genre_artist_album": ("Gênero / Artista / Álbum / 01 - Título", "{genre}/{albumartist}/{album}/{track} - {title}"),
    "artist_only": ("Artista / Artista - Título", "{albumartist}/{artist} - {title}"),
    "letter_artist_album": ("A-Z / Artista / Álbum / 01 - Título", "{letter}/{albumartist}/{album}/{track} - {title}"),
    "custom": ("Personalizado (definido em Configurações)", None),
}
TOKENS = ("albumartist", "artist", "album", "title", "track", "year", "genre", "letter", "disc")
DEFAULT_CUSTOM = "{albumartist}/{year} - {album}/{track} - {title}"
CUSTOM = [DEFAULT_CUSTOM]  # formato personalizado atual (vem das Configurações)


def check_pattern(tpl: str) -> str | None:
    """Erro (texto) se o formato personalizado não serve; None se está ok."""
    tpl = (tpl or "").strip()
    if "{title}" not in tpl:
        return "o formato precisa ter {title}"
    if ".." in tpl or ":" in tpl or tpl.startswith(("/", "\\")):
        return "use só nomes de pasta, sem '..', ':' ou barra no começo"
    bad = [t for t in re.findall(r"\{([^}]*)\}", tpl) if t not in TOKENS]
    if bad or tpl.count("{") != tpl.count("}"):
        return "campo desconhecido: " + ", ".join("{" + b + "}" for b in bad) if bad else "chaves { } sem par"
    return None


def set_custom(tpl: str | None) -> None:
    CUSTOM[0] = tpl if tpl and not check_pattern(tpl) else DEFAULT_CUSTOM


def _tidy(path: str) -> str:
    """Tira pedaços vazios do formato personalizado: 'Ana/ - Disco/ - Canção' -> 'Ana/Disco/Canção'."""
    parts = []
    for seg in path.replace("\\", "/").split("/"):
        seg = re.sub(r"\s+", " ", seg)
        seg = re.sub(r"(\s*-\s*){2,}", " - ", seg)
        seg = re.sub(r"^[\s\-–]+|[\s\-–]+$", "", seg)
        if seg:
            parts.append(seg)
    return "/".join(parts)
LRCLIB = "lrclib:"  # operação que cria o .lrc a partir da letra baixada (não há arquivo de origem)
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}
LYRIC_EXTS = (".lrc", ".txt")
SOURCE_GONE = "Arquivo de origem não existe mais"
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def safe(s: str | None, fallback: str) -> str:
    s = (s or "").strip() or fallback
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", s.replace(":", " -").replace("/", "-"))
    s = re.sub(r"\s+", " ", s).strip(" .") or fallback
    if s.lower() in RESERVED:
        s = "_" + s
    return s[:100].rstrip(" .")


def dest_for(p: dict, pattern: str) -> str:
    """Caminho relativo (sem extensão) para um arquivo, a partir da proposta."""
    custom = pattern == "custom"
    tpl = CUSTOM[0] if custom else PATTERNS.get(pattern, PATTERNS["artist_album"])[1]
    aa = p.get("albumartist") or p.get("artist")
    if not p.get("album"):  # sem álbum -> Singles
        tpl = re.sub(r"\{year\} - \{album\}|\{album\}", "Singles", tpl).replace("{track} - ", "")
    if not str(p.get("tracknumber") or "").isdigit():  # sem número (ou "A1" de vinil): sem "01 - "
        tpl = tpl.replace("{track} - ", "")
    if not p.get("date"):
        tpl = tpl.replace("{year} - ", "")
    letter = safe(aa, "#")[0].upper()
    vals = {
        "albumartist": safe(aa, tr("Artista desconhecido")),
        "artist": safe(p.get("artist"), tr("Artista desconhecido")),
        "album": safe(p.get("album"), "Singles"),
        "title": safe(p.get("title"), tr("Sem título")),
        "genre": safe(p.get("genre"), tr("Sem gênero")),
        "year": safe(p.get("date"), ""),
        "track": f"{int(p['tracknumber']):02d}" if str(p.get("tracknumber") or "").isdigit() else "",
        "letter": letter if letter.isalpha() else "#",
        "disc": safe(p.get("discnumber"), ""),
    }
    if p.get("discnumber") and str(p["discnumber"]) not in ("", "1") and vals["track"] and "{disc}" not in tpl:
        vals["track"] = f"{p['discnumber']}-{vals['track']}"
    if not custom:
        return tpl.format(**vals)
    try:
        return _tidy(tpl.format(**vals)) or vals["title"]
    except (KeyError, IndexError, ValueError):
        return PATTERNS["artist_album"][1].format(**vals)


class DirCache:
    """Lê cada pasta uma vez só. Em pasta de rede (NAS) cada consulta custa ~20 ms:
    perguntar arquivo por arquivo deixava a prévia de milhares de músicas parada por minutos."""

    def __init__(self):
        self._dirs: dict[str, dict[str, str]] = {}

    def files(self, d) -> dict[str, str]:
        """{nome em minúsculas: nome real} dos arquivos da pasta (vazio se não existir)."""
        k = os.path.normcase(str(d))
        if k not in self._dirs:
            try:
                with os.scandir(d) as it:
                    self._dirs[k] = {os.path.normcase(e.name): e.name for e in it if e.is_file()}
            except OSError:
                self._dirs[k] = {}
        return self._dirs[k]

    def exists(self, path: Path) -> bool:
        return os.path.normcase(path.name) in self.files(path.parent)


def inplace_root(conn: sqlite3.Connection, job_id: int, root: str, pattern: str) -> str:
    """Reorganizar no lugar a pasta de um artista (ou de um álbum): o formato já começa pelo artista,
    então a raiz certa é a pasta de cima. Antes, 'Storage/Eminem' virava 'Storage/Eminem/Eminem/...'."""
    rows = [dict(r) for r in conn.execute("SELECT p.* FROM files f JOIN proposals p ON p.file_id=f.id "
                                          "WHERE f.job_id=? AND f.error IS NULL", (job_id,))]
    if not rows:
        return root
    rels = [dest_for(r, pattern).split("/") for r in rows]
    path = Path(root)
    for k in (2, 1):
        tail = [_same_name(x) for x in path.parts[-k:]]
        if len(path.parts) > k and \
                sum([_same_name(x) for x in r[:k]] == tail for r in rels if len(r) > k) >= 0.8 * len(rels):
            return str(path.parents[k - 1])
    return root


class ExistingSongs:
    """Músicas que já estão nas pastas de destino (e não fazem parte desta análise): levar de novo
    criava 'X (2).flac' com a mesma música. Mesma pasta + mesmo título + duração parecida = a mesma."""

    def __init__(self, cache: DirCache, ours: set[str]):
        self.cache, self.ours = cache, ours
        self._dirs: dict[str, list[tuple[str, float, str]]] = {}

    def _songs(self, d: Path) -> list[tuple[str, float, str]]:
        k = _same_name(d)
        if k not in self._dirs:
            from mlo.analyze import key, parse_filename, TITLE_FEAT_RE
            from mlo.scanner import AUDIO_EXTS
            from mlo.tags import read_tags
            out = []
            try:  # unidade mapeada (Z:\) e caminho de rede (\\NAS\...) são a mesma pasta
                real = d.resolve()
            except OSError:
                real = d
            for name in self.cache.files(d).values():
                p = d / name
                if Path(name).suffix.lower() not in AUDIO_EXTS or _same_name(p) in self.ours \
                        or _same_name(real / name) in self.ours:
                    continue
                t = read_tags(p)
                title = (t.tags or {}).get("title") or parse_filename(name).get("title")
                if title and t.duration:
                    out.append((key(TITLE_FEAT_RE.sub("", title) or title), t.duration, str(p)))
            self._dirs[k] = out
        return self._dirs[k]

    def find(self, d: Path, title: str | None, duration: float | None) -> str | None:
        if not title or not duration or not self.cache.files(d):
            return None
        from mlo.analyze import key, TITLE_FEAT_RE
        k = key(TITLE_FEAT_RE.sub("", title) or title)
        return next((p for t, dur, p in self._songs(d) if t == k and abs(dur - duration) <= 3), None)


def inside(p: Path, root: Path) -> bool:
    """p está dentro de root? (sem diferenciar maiúsculas nem o jeito de gravar o acento)"""
    return len(p.parts) > len(root.parts) and [_same_name(x) for x in p.parts[:len(root.parts)]] ==         [_same_name(x) for x in root.parts]


def _same_name(p) -> str:
    """Compara caminhos como o Windows/NAS: sem diferenciar maiúsculas nem o jeito de gravar o acento."""
    return unicodedata.normalize("NFC", os.path.normcase(str(p))).casefold()


def copied_before(conn: sqlite3.Connection) -> dict[str, list[tuple[str, float]]]:
    """{origem: [(destino, quando)]} das cópias já feitas: repetir a organização só leva o que falta."""
    out: dict[str, list] = {}
    for r in conn.execute("SELECT o.src, o.dst, j.created_at FROM operations o JOIN jobs j ON j.id=o.job_id "
                          "WHERE o.status='done' AND o.mode='copy'"):
        try:
            when = datetime.fromisoformat(r["created_at"]).timestamp()
        except (ValueError, TypeError):
            continue
        out.setdefault(_same_name(r["src"]), []).append((r["dst"], when))
    return out


def _numbered_like(dst: Path, base: Path) -> bool:
    """dst é o base, ou o base numerado: 'X (2).flac'?"""
    if _same_name(dst) == _same_name(base):
        return True
    plain = dst.with_name(re.sub(r" \(\d+\)$", "", dst.stem) + dst.suffix)
    return _same_name(plain) == _same_name(base)


MIN_CONFIDENCE = 70  # abaixo disso a proposta é duvidosa: fica de fora até o usuário revisar


def needs_review(row: dict) -> str | None:
    """Por que esta música não deve ser organizada sozinha? 'Não identificada' / 'Precisa de revisão' / None.
    O que o usuário editou à mão nunca é barrado: a decisão dele vale."""
    if row.get("edited"):
        return None
    local = (row.get("source") or "local") == "local"
    if local and not (row.get("artist") or "").strip():
        return "Não identificada"
    # confiança baixa só barra o que veio de busca online; a análise local perde pontos por tag faltando
    # (sem álbum, sem faixa) e isso não é dúvida sobre quem é a música
    if row.get("online_status") == "unsure" or (not local and (row.get("confidence") or 0) < MIN_CONFIDENCE):
        return "Precisa de revisão"
    return None


def build_plan(conn: sqlite3.Connection, job_id: int, dest_root: str, pattern: str,
               skip_dups: bool = True, images: bool = False, lyrics: bool = False,
               mode: str = "copy", include_unsure: bool = False,
               file_ids: set[int] | None = None, replace_dir: str | None = None) -> list[dict]:
    """replace_dir: a mesma música sem perda chegando onde a biblioteca tem a versão com perda entra no
    lugar dela, e a antiga vai para replace_dir (mesmo caminho relativo). Sem ele, vai para revisão."""
    rows = [dict(r) for r in conn.execute(
        """SELECT f.id AS file_id, f.path, f.ext, f.error, f.mtime, f.duration, f.hold, f.gone, f.quality, p.* FROM files f
           JOIN proposals p ON p.file_id=f.id WHERE f.job_id=? ORDER BY f.path""", (job_id,))]
    if file_ids is not None:
        rows = [r for r in rows if r["file_id"] in file_ids]
    root = Path(dest_root)
    cache = DirCache()
    prev = copied_before(conn) if mode == "copy" else {}
    taken: set[str] = set()  # destinos já usados no plano
    existing = ExistingSongs(cache, {_same_name(r["path"]) for r in rows})
    plan = []
    replaced: list[dict] = []  # versões com perda que saem da biblioteca (depois que a nova chegar)
    for r in rows:
        item = {"file_id": r["file_id"], "src": r["path"], "status": "ok", "note": "", "lyr": bool(r.get("lyrics"))}
        if r["error"]:
            item.update(status="skip", note="Arquivo ilegível", dst="")
            plan.append(item); continue
        if skip_dups and r["dup_of"]:
            item.update(status="skip", note="Duplicata (mantida a melhor versão)", dst="")
            plan.append(item); continue
        if r.get("gone"):
            item.update(status="skip", note="Descartada/apagada", dst="")
            plan.append(item); continue
        if r.get("hold"):
            item.update(status="skip", dst="", note="Marcada para revisar" if r["hold"] == "review" else "Não organizar")
            if r["hold"] == "review":
                item["review"] = True
            plan.append(item); continue
        why_not = needs_review(r)
        if why_not and (why_not == "Não identificada" or not include_unsure):
            item.update(status="skip", note=why_not, dst="", review=True)
            plan.append(item); continue
        rel = dest_for(r, pattern)
        base = root / (rel + (r["ext"] or Path(r["path"]).suffix.lower()))
        own = os.path.normcase(r["path"])
        again = next((d for d, when in prev.get(_same_name(r["path"]), ())
                      if _numbered_like(Path(d), base) and (r["mtime"] or 0) <= when + 2 and cache.exists(Path(d))), None)
        if again:
            taken.add(_same_name(again))
            item.update(status="skip", note="Já copiada antes", dst=again, copied=True)
            plan.append(item); continue
        there = existing.find(base.parent, r.get("title"), r.get("duration"))
        other = None if there else _other_format(base, cache)
        old = Path(there) if there else base.with_suffix(other) if other else None
        if old and replace_dir and _upgrade(r, old, root, Path(replace_dir), cache, taken):
            new = old.with_suffix(base.suffix)
            parked = Path(replace_dir) / old.relative_to(root)
            taken.add(_same_name(new))
            item.update(dst=str(new), note=f"Troca a versão {old.suffix.lower()} (a antiga vai para "
                                           f"{Path(replace_dir).name})", replaces=str(old), parked=str(parked))
            plan.append(item)
            replaced.append({"file_id": None, "src": str(old), "dst": str(parked), "kind": "replaced",
                             "status": "ok", "note": f"Trocada pela versão {base.suffix.lower()}"})
            continue
        if there:
            item.update(status="skip", note="Essa música já está na pasta de destino", dst=there)
            plan.append(item); continue
        if other:  # 'X.flac' chegando e 'X.mp3' já lá: a mesma música em outro formato — quem decide é o usuário
            item.update(status="skip", note=f"Já existe no destino em {other}", dst="", review=True)
            plan.append(item); continue

        def is_own(p: Path) -> bool:  # resolve() no NAS é lento: só quando o nome já bate
            return os.path.normcase(p.name) == os.path.basename(own) and os.path.normcase(str(p.resolve())) == own

        dst, i, why = base, 2, ""
        # primeiro nome livre: base, base (2), base (3)... — o próprio arquivo conta como livre,
        # assim 'X.flac' e 'X (2).flac' com as mesmas tags ficam onde estão (antes virava 'X (2) (2)')
        while True:
            if _same_name(dst) in taken:
                why = why or "Nome repetido — numerado"
            elif is_own(dst):
                break
            elif cache.exists(dst):
                why = why or "Já existia um arquivo com esse nome — numerado"
            else:
                break
            dst = base.with_name(f"{base.stem} ({i}){base.suffix}"); i += 1
        taken.add(_same_name(dst))
        if is_own(dst):
            item.update(status="skip", note="Já está no lugar certo", dst=r["path"], same=True)
            plan.append(item); continue
        if why:
            item.update(status="warn", note=why)
        item["dst"] = str(dst)
        plan.append(item)
    if images or lyrics:
        plan += extra_items(plan, images, lyrics, cache, prev)
    return plan + replaced


FAKE_LOSSLESS = ("convertido de", "alta resolução falsa", "Erro ao decodificar")


def _upgrade(r: dict, old: Path, root: Path, replace_dir: Path, cache: "DirCache", taken: set) -> bool:
    """A que chega é sem perda de verdade (qualidade já medida, sem sinal de conversão) e a que está lá é
    com perda, dentro da biblioteca, e o nome novo está livre?"""
    from mlo.quality import LOSSLESS, LOSSY
    ext = (r.get("ext") or Path(r["path"]).suffix).lower()
    if ext not in LOSSLESS or old.suffix.lower() not in LOSSY or r.get("quality") is None:
        return False
    try:
        notes = json.loads(r["quality"] or "[]")
    except ValueError:
        return False
    if any(k in str(n) for n in notes for k in FAKE_LOSSLESS):
        return False
    new = old.with_suffix(ext)
    return inside(old, root) and not inside(replace_dir, root) and not cache.exists(new) \
        and _same_name(new) not in taken


def _other_format(base: Path, cache: DirCache) -> str | None:
    """Extensão de áudio diferente com o mesmo nome já no destino ('.mp3' para 'X.flac'), ou None."""
    from mlo.scanner import AUDIO_EXTS
    names = cache.files(base.parent)
    for ext in sorted(AUDIO_EXTS - {base.suffix.lower()}):
        if names.get(os.path.normcase(base.stem + ext)):
            return ext
    return None


def _free(dst: Path, taken: set, cache: DirCache) -> tuple[Path, bool]:
    """Nome livre no destino (numera se já existir no disco ou no plano)."""
    base, i, renamed = dst, 2, False
    while cache.exists(dst) or os.path.normcase(str(dst)) in taken:
        dst = base.with_name(f"{base.stem} ({i}){base.suffix}"); i += 1; renamed = True
    return dst, renamed


def extra_items(plan: list[dict], images: bool, lyrics: bool, cache: DirCache | None = None,
                prev: dict | None = None) -> list[dict]:
    """Imagens da pasta de origem e letras (.lrc/.txt com o mesmo nome) vão junto com as músicas."""
    songs = [p for p in plan if p["status"] in ("ok", "warn") and p.get("dst")]
    taken = {os.path.normcase(p["dst"]) for p in songs}
    out: list[dict] = []
    cache = cache or DirCache()

    def add(src, dst: Path, kind: str, file_id=None):
        if any(_same_name(d) == _same_name(dst) and cache.exists(dst)
               for d, _ in (prev or {}).get(_same_name(src), ())):
            return  # já levado numa organização anterior
        dst, renamed = _free(dst, taken, cache)
        taken.add(os.path.normcase(str(dst)))
        out.append({"file_id": file_id, "src": str(src), "dst": str(dst), "kind": kind,
                    "status": "warn" if renamed else "ok", "note": "Nome repetido — numerado" if renamed else ""})

    if lyrics:
        seen: set[str] = set()  # 'X.flac' e 'X.mp3' dividem a mesma 'X.lrc': vai uma vez só
        for p in songs:
            src = Path(p["src"])
            names = cache.files(src.parent)
            for ext in LYRIC_EXTS:
                real = names.get(os.path.normcase(src.stem + ext))
                if real and os.path.normcase(str(src.parent / real)) not in seen:
                    seen.add(os.path.normcase(str(src.parent / real)))
                    dst = Path(p["dst"]).with_suffix(ext)
                    if p.get("parked") and cache.exists(dst):  # a letra da versão antiga fica (mesmo nome)
                        dst = Path(p["parked"]).with_name(Path(p["parked"]).stem + " (nova)" + ext)
                    add(src.parent / real, dst, "lyrics")
        # sem letra na pasta, mas encontrada no LRCLIB: cria o .lrc junto da música (também nas que já
        # estão no lugar certo)
        for p in songs + [p for p in plan if p.get("same")] + [p for p in plan if p.get("copied")]:
            src = Path(p["src"])
            if cache.exists(Path(p["dst"]).with_suffix(".lrc")):
                continue  # a música já tem o .lrc dela no destino: 'X (2).lrc' nenhum player lê
            names = cache.files(src.parent)
            if p.get("lyr") and p.get("file_id") and not any(
                    names.get(os.path.normcase(src.stem + e)) for e in LYRIC_EXTS):
                add(f"{LRCLIB}{p['file_id']}", Path(p["dst"]).with_suffix(".lrc"), "lyrics", p["file_id"])
    if images:
        by_dir: dict[str, Counter] = {}
        for p in songs:
            by_dir.setdefault(str(Path(p["src"]).parent), Counter())[str(Path(p["dst"]).parent)] += 1
        for src_dir, dests in sorted(by_dir.items()):
            target = Path(dests.most_common(1)[0][0])  # a pasta que recebeu mais músicas dessa origem
            for name in sorted(cache.files(src_dir).values()):
                f = Path(src_dir) / name
                if f.suffix.lower() in IMAGE_EXTS and not name.startswith("._"):
                    if os.path.normcase(str(target / f.name)) in taken:
                        continue  # mesma imagem vinda de outra pasta para o mesmo álbum
                    add(f, target / f.name, "image")
    return out


def write_tags(path: Path, p: dict) -> str | None:
    """Grava as tags propostas no arquivo (usado só na cópia/destino). Devolve aviso ou None."""
    try:
        audio = mutagen.File(str(path), easy=True)
        if audio is None:
            return "formato sem suporte para gravar tags"
        if audio.tags is None:
            audio.add_tags()
        mapping = {"title": "title", "artist": "artist", "album": "album", "albumartist": "albumartist",
                   "date": "date", "tracknumber": "tracknumber", "discnumber": "discnumber", "genre": "genre"}
        for src, dst in mapping.items():
            v = p.get(src)
            if v and _keeps(audio, dst, v):
                continue  # o arquivo já diz isso (com data completa ou mais valores): não empobrecer
            if not v and dst in audio and is_unknown(str(audio[dst][0]) if audio[dst] else ""):
                del audio[dst]  # remove 'Unknown Album' e similares
            elif v:
                try:
                    audio[dst] = str(v)
                except (KeyError, ValueError, TypeError):
                    pass
        _set_extras(audio, p)
        for k in MBID_KEYS:  # IDs do MusicBrainz/AcoustID, nos mesmos campos que o Picard usa
            v = p.get(k)
            try:
                if v and not _keeps(audio, MBID_NAMES[k], v):
                    audio[MBID_NAMES[k]] = str(v)
            except (KeyError, ValueError, TypeError):
                pass
        audio.save()
    except Exception as e:  # nunca derrubar a tarefa por causa de tag
        return f"tags não gravadas ({type(e).__name__})"
    if p.get("cover"):
        warn = covers.embed(path, p["cover"])
        if warn:  # link da capa não existe mais: tenta outra fonte
            try:
                alt = covers.other_cover(p.get("albumartist") or p.get("artist"), p.get("album"), p.get("title"))
            except Exception:
                alt = None
            if alt and alt != p["cover"]:
                warn = covers.embed(path, alt)
        return warn
    return None


FILL_KEYS = ("title", "artist", "album", "albumartist", "date", "tracknumber", "discnumber", "genre")


def _keeps(audio, k: str, v) -> bool:
    """O valor atual do arquivo já contém o proposto? ['Hip Hop', 'Pop Rap'] contém 'Hip Hop';
    '2014-06-20' contém '2014'; '03' é o mesmo que '3'."""
    try:
        cur = [str(x).strip() for x in audio[k]]
    except (KeyError, ValueError, TypeError):
        return False
    if not cur:
        return False
    first, v = cur[0], str(v)
    if k == "date":
        return first == v or first.startswith(v) and year_of(first) == v
    if k in ("tracknumber", "discnumber"):
        n = _split_total(first)[0] or ""
        return first == v or "/" not in v and n.isdigit() and v.isdigit() and int(n) == int(v)
    return first == v


BACKUP_KEYS = ("title", "artist", "album", "albumartist", "date", "tracknumber", "discnumber", "genre",
               *EXTRA_KEYS, *EXTRA_ID3.values(), *MBID_NAMES.values())


def backup_tags(path: Path) -> str | None:
    """Tudo o que write_tags pode mudar, com todos os valores (para o Desfazer)."""
    try:
        audio = mutagen.File(str(path), easy=True)
        if audio is None:
            return None
        tags = {}
        for k in dict.fromkeys(BACKUP_KEYS):
            try:
                if audio.tags is not None and k in audio:
                    tags[k] = [str(x) for x in audio[k]]
            except (KeyError, ValueError, TypeError):
                pass
        return json.dumps({"tags": tags, "cover": covers.has_embedded(path)}, ensure_ascii=False)
    except Exception:
        return None


def _retry(fn, *args):
    """NAS às vezes nega acesso por um instante (antivírus, outro programa lendo): espera e tenta de novo."""
    for wait in (0.5, 1, 2, 4, None):
        try:
            return fn(*args)
        except OSError as e:
            transient = isinstance(e, PermissionError) or getattr(e, "winerror", None) in (
                32, 33, 53, 54, 59, 64, 67, 121, 1231)
            if wait is None or not transient:
                raise
            time.sleep(wait)


def _unlink_quiet(p: Path) -> None:
    try:
        _retry(p.unlink)
    except OSError:
        pass


def _copy_to(src, dst: Path) -> None:
    """Copia com nome provisório; se falhar de vez, não deixa o .mlo-tmp para trás."""
    tmp = dst.with_name(dst.name + ".mlo-tmp")
    try:
        _retry(shutil.copy2, str(src), str(tmp))
        _retry(os.replace, tmp, dst)
    except OSError:
        _unlink_quiet(tmp)
        raise


def _set_extras(audio, p: dict, delete_missing: bool = False) -> None:
    """Tags extras (total de faixas/discos, ISRC, gravadora...). Cada formato guarda de um jeito;
    o que o formato não aceita é ignorado sem erro."""
    def put(k, v):
        try:
            if v:
                if not _keeps(audio, k, v):
                    audio[k] = str(v)
            elif delete_missing and k in audio:
                del audio[k]
        except (KeyError, ValueError, TypeError):
            pass

    if isinstance(audio.tags, VCommentDict):  # FLAC / OGG / Opus: cada uma no seu campo
        for k in EXTRA_KEYS:
            put(k, p.get(k))
        return
    if p.get("tracknumber") and p.get("tracktotal"):  # MP3 / M4A: "3/12"
        put("tracknumber", f"{p['tracknumber']}/{p['tracktotal']}")
    if p.get("discnumber") and p.get("disctotal"):
        put("discnumber", f"{p['discnumber']}/{p['disctotal']}")
    for k, name in EXTRA_ID3.items():
        put(name, p.get(k))


def is_remote(path: Path) -> bool:
    """Pasta de rede (caminho de NAS ou unidade mapeada)?"""
    s = str(path)
    if s.startswith(("\\\\", "//")):
        return True
    if os.name == "nt" and len(s) > 1 and s[1] == ":":
        try:
            import ctypes
            return ctypes.windll.kernel32.GetDriveTypeW(s[:2] + "\\") == 4  # DRIVE_REMOTE
        except Exception:
            return False
    return False


def execute_op(conn: sqlite3.Connection | None, op: dict, row: dict | None = None,
               cleanup: bool = True) -> tuple[str, str | None]:
    """Executa uma operação. row = proposta já lida (para rodar em paralelo sem usar o banco);
    cleanup=False deixa a remoção de pastas vazias para quem chama (no fim da tarefa)."""
    if op["src"].startswith(LRCLIB):
        return _write_lyrics(conn, op, row)
    src, dst = Path(op["src"]), Path(op["dst"])
    if not src.exists():
        return "error", SOURCE_GONE
    if row is None and conn is not None and op["write_tags"] and op.get("file_id"):
        row = conn.execute("SELECT * FROM proposals WHERE file_id=?", (op["file_id"],)).fetchone()
    if os.path.normcase(str(src)) == os.path.normcase(str(dst)):  # já no lugar: só corrige as tags
        op["backup"] = op.get("backup") or (backup_tags(dst) if row else None)
        return "done", write_tags(dst, dict(row)) if row else None
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        return "error", "Destino já existe"
    warn = None
    if op["mode"] == "move":
        op["backup"] = op.get("backup") or (backup_tags(src) if row else None)
        _retry(shutil.move, str(src), str(dst))  # dentro do mesmo NAS é só renomear (rápido)
        if cleanup:
            _remove_empty_parents(src.parent)  # pasta antiga vazia não fica para trás
        if row:
            warn = write_tags(dst, dict(row))
    elif row and is_remote(dst):
        # destino na rede: prepara tags e capa no PC e envia uma vez só (antes ia e voltava várias vezes)
        fd, local = tempfile.mkstemp(suffix=src.suffix, prefix="tagwise-")
        os.close(fd)
        try:
            _retry(shutil.copy2, str(src), local)
            warn = write_tags(Path(local), dict(row))
            _copy_to(local, dst)
        finally:
            try:
                os.remove(local)
            except OSError:
                pass
    else:
        _copy_to(src, dst)
        if row:
            warn = write_tags(dst, dict(row))
    return "done", warn


def _write_lyrics(conn, op: dict, row: dict | None) -> tuple[str, str | None]:
    if row is None and conn is not None:
        row = conn.execute("SELECT lyrics FROM proposals WHERE file_id=?", (op["file_id"],)).fetchone()
    text = (dict(row) if row else {}).get("lyrics")
    if not text:
        return "error", "Letra não encontrada"
    dst = Path(op["dst"])
    if dst.exists():
        return "error", "Destino já existe"
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".mlo-tmp")
    try:
        _retry(lambda: tmp.write_text(text, encoding="utf-8"))
        _retry(os.replace, tmp, dst)
    except OSError:
        _unlink_quiet(tmp)
        raise
    return "done", None


def undo_op(op: dict, conn: sqlite3.Connection | None = None,
            stop_at: list[Path] | None = None) -> tuple[str, str | None]:
    """stop_at: pastas da organização (destino e análise); a limpeza de pastas vazias não sai delas."""
    src, dst = Path(op["src"]), Path(op["dst"])
    if op["src"].startswith(LRCLIB):  # letra criada pelo app: só apaga
        if dst.exists():
            dst.unlink()
            _remove_empty_parents(dst.parent, stop_at=stop_at)
        return "undone", None
    if not dst.exists():
        return "error", "Arquivo de destino não existe mais"
    same = os.path.normcase(str(src)) == os.path.normcase(str(dst))
    if op["mode"] == "move":
        if src.exists() and not same:
            return "error", "Já existe um arquivo no local original"
        if not same:
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
        if conn is not None and op.get("write_tags") and op.get("file_id"):
            # o arquivo movido é o original: devolve as tags que ele tinha antes
            orig = conn.execute("SELECT * FROM tags_original WHERE file_id=?", (op["file_id"],)).fetchone()
            if orig or op.get("backup"):
                restore_tags(src, dict(orig or {}), op.get("backup"))
    else:
        dst.unlink()
    _remove_empty_parents(dst.parent, stop_at=stop_at)
    return "undone", None


def restore_tags(path: Path, orig: dict, backup: str | None = None) -> None:
    if backup:
        try:
            b = json.loads(backup)
            audio = mutagen.File(str(path), easy=True)
            if audio is not None and audio.tags is not None:
                for k in dict.fromkeys(BACKUP_KEYS):
                    try:
                        if k in b["tags"]:
                            if [str(x) for x in (audio[k] if k in audio else [])] != b["tags"][k]:
                                audio[k] = b["tags"][k]
                        elif k in audio:
                            del audio[k]
                    except (KeyError, ValueError, TypeError):
                        pass
                audio.save()
            if not b["cover"] and covers.has_embedded(path):
                covers.remove(path)
        except Exception:
            pass
        return
    try:  # organizações antigas, sem backup: só o primeiro valor de cada tag
        audio = mutagen.File(str(path), easy=True)
        if audio is None or audio.tags is None:
            return
        for k in ("title", "artist", "album", "albumartist", "date", "tracknumber", "discnumber", "genre"):
            v = orig.get(k)
            try:
                if v:
                    if not _keeps(audio, k, v):
                        audio[k] = str(v)
                elif k in audio:
                    del audio[k]
            except (KeyError, ValueError, TypeError):
                pass
        _set_extras(audio, orig, delete_missing=True)
        audio.save()
    except Exception:
        pass  # desfazer a posição do arquivo é o principal; tag é melhor esforço


def _remove_empty_parents(d: Path, depth: int = 4, stop_at: list[Path] | None = None) -> None:
    """Apaga as pastas vazias subindo a partir de d. Com stop_at, só as que estão DENTRO de uma dessas
    pastas (a própria pasta analisada/destino nunca: no NAS a _MOVER e a pasta de cima ficam)."""
    for _ in range(depth):
        if stop_at is not None and (not any(inside(d, r) for r in stop_at)
                                    or any(_same_name(d) == _same_name(r) for r in stop_at)):
            return
        try:
            d.rmdir()  # só remove se estiver vazia
        except OSError:
            return
        d = d.parent
