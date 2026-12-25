"""Descoberta de arquivos e registro incremental no banco (sem alterar a origem)."""
import os
import unicodedata
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

import mutagen

from mlo import i18n
from mlo.tags import EXTRA_KEYS, MBID_KEYS, TAG_KEYS, TagResult, read_mbids, read_tags

AUDIO_EXTS = frozenset({".flac", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav",
                        ".aiff", ".aif", ".ape", ".wv", ".wma"})
INFO_KEYS = ("bitrate", "samplerate", "bits", "channels")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _skip_set(skip) -> set[str]:
    out = set()
    for p in skip or ():
        if not str(p).strip() or str(p) == ".":
            continue
        out.add(os.path.normcase(os.path.abspath(p)))
        try:
            out.add(os.path.normcase(str(Path(p).resolve())))
        except OSError:
            pass
    return out


def iter_audio_entries(roots: list[Path], skip=()) -> Iterator[tuple[Path, int, float]]:
    """(caminho, tamanho, data) de cada música. Lê cada pasta uma vez: no Windows o tamanho e a
    data vêm junto com a listagem, sem uma consulta extra por arquivo (no NAS isso pesa muito).
    skip: pastas que não entram (descarte e lixeira configurados, mesmo com outro nome)."""
    skipped = _skip_set(skip)
    for root in roots:
        stack = [str(root)]
        while stack:
            d = stack.pop()
            try:
                with os.scandir(d) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError:
                continue
            subdirs = []
            for e in entries:
                try:
                    if e.is_dir(follow_symlinks=False):
                        if not e.name.startswith(".") and unicodedata.normalize("NFC", e.name) not in SKIP_NAMES \
                                and not (skipped and os.path.normcase(os.path.abspath(e.path)) in skipped):
                            subdirs.append(e.path)
                        continue
                    if e.name.startswith("._") or e.name.endswith(".mlo-tmp"):
                        continue  # lixo do macOS / cópia incompleta
                    if os.path.splitext(e.name)[1].lower() in AUDIO_EXTS and e.is_file():
                        st = e.stat()
                        yield Path(e.path), st.st_size, st.st_mtime
                except OSError:
                    continue
            stack.extend(reversed(subdirs))


# Pastas que o Tagwise cria, no idioma do app. Nenhuma delas entra nas análises, em nenhum idioma.
SPECIAL = {
    "dup": {"pt": "_Duplicadas", "en": "_Duplicates", "es": "_Duplicadas"},        # cópias separadas
    "discard": {"pt": "_Descarte", "en": "_Discarded", "es": "_Descartadas"},
    "trash": {"pt": "_LIXEIRA", "en": "_Trash", "es": "_Papelera"},
    "review": {"pt": "_Revisar", "en": "_Review", "es": "_Revisar"},               # automática: com dúvida
    "replaced": {"pt": "_Substituídas", "en": "_Replaced", "es": "_Reemplazadas"},  # automática: trocada pela sem perda
}
DUP_DIR, REVIEW_DIR, REPLACED_DIR = (SPECIAL[k]["pt"] for k in ("dup", "review", "replaced"))
HIDDEN_DIRS = (*SPECIAL["discard"].values(), *SPECIAL["trash"].values())
SKIP_NAMES = frozenset({"$RECYCLE.BIN"} | {n for v in SPECIAL.values() for n in v.values()})


def special_name(kind: str, parent: Path) -> str:
    """Nome da pasta especial em parent. Se já existe uma (de outro idioma ou versão), continua nela."""
    names = SPECIAL[kind]
    mine = names.get(i18n.lang(), names["en"])
    return next((n for n in (mine, *names.values()) if (Path(parent) / n).is_dir()), mine)


def iter_audio_files(roots: list[Path], skip=()) -> Iterator[Path]:
    for p, _, _ in iter_audio_entries(roots, skip):
        yield p


def known_files(conn: sqlite3.Connection) -> dict:
    """Tudo o que já foi lido antes, de uma vez (antes: uma consulta ao banco por arquivo)."""
    return {r["path"]: (r["id"], r["size"], r["mtime"], r["error"], r["mbids_read"])
            for r in conn.execute("SELECT id, path, size, mtime, error, mbids_read FROM files")}


def probe(entry: tuple[Path, int, float], known: dict) -> tuple:
    """Parte lenta (roda em paralelo): decide se precisa ler e lê as tags."""
    path, size, mtime = entry
    k = known.get(str(path))
    if k and k[3] is None and k[1] == size and k[2] == mtime:
        if len(k) > 4 and not k[4]:  # analisado antes da v1.2: lê só os IDs do MusicBrainz, uma vez
            return ("mbids", k[0], read_mbids_file(path))
        return ("skip", k[0])
    return ("read", path, size, mtime, read_tags(path))


def read_mbids_file(path: Path) -> dict:
    """Só os IDs do MusicBrainz/AcoustID (uma abertura do arquivo). Ilegível = nenhum."""
    try:
        audio = mutagen.File(str(path), easy=True)
        return read_mbids(audio.tags if audio is not None else None)
    except Exception:
        return dict.fromkeys(MBID_KEYS)


def save_probe(conn: sqlite3.Connection, job_id: int | None, res: tuple) -> str:
    """Parte rápida (uma thread só): grava no banco. Não faz commit (quem chama agrupa)."""
    if res[0] == "skip":
        # o arquivo está aí: se estava marcado como descartado/apagado, voltou (nova cópia no mesmo caminho)
        conn.execute("UPDATE files SET job_id=?, gone=NULL, gone_job=NULL WHERE id=?", (job_id, res[1]))
        return "skipped"
    if res[0] == "mbids":  # sem mexer na data do arquivo (reler apagaria qualidade e impressão digital)
        _, file_id, ids = res
        conn.execute("UPDATE files SET job_id=?, mbids_read=1, gone=NULL, gone_job=NULL WHERE id=?", (job_id, file_id))
        sets = ", ".join(f"{k}=COALESCE({k},?)" for k in MBID_KEYS)
        vals = [ids.get(k) for k in MBID_KEYS]
        conn.execute(f"UPDATE tags_original SET {sets} WHERE file_id=?", (*vals, file_id))
        conn.execute(f"UPDATE proposals SET {sets} WHERE file_id=? AND edited=0", (*vals, file_id))
        return "skipped"
    _, path, size, mtime, r = res
    r: TagResult
    info = [r.info.get(k) for k in INFO_KEYS]
    cur = conn.execute(
        """INSERT INTO files(path,size,mtime,ext,duration,error,scanned_at,job_id,bitrate,samplerate,bits,channels,
                             mbids_read)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1)
           ON CONFLICT(path) DO UPDATE SET size=excluded.size, mtime=excluded.mtime,
             duration=excluded.duration, error=excluded.error, scanned_at=excluded.scanned_at,
             job_id=excluded.job_id, bitrate=excluded.bitrate, samplerate=excluded.samplerate,
             bits=excluded.bits, channels=excluded.channels, quality=NULL, cutoff=NULL, sound=NULL,
             mbids_read=1, gone=NULL, gone_job=NULL
           RETURNING id""",
        (str(path), size, mtime, path.suffix.lower(), r.duration, r.error, now(), job_id, *info))
    file_id = cur.fetchone()[0]
    old = conn.execute("SELECT title, artist FROM tags_original WHERE file_id=?", (file_id,)).fetchone()
    if old and tuple(old) != (r.tags["title"], r.tags["artist"]):
        # agora é outra música neste caminho: o que se sabia da anterior não vale mais
        conn.execute("UPDATE proposals SET source='local', cover=NULL, lyrics=NULL, lyrics_status=NULL, online_status=NULL, "
                     "online_job=NULL, album_fix=NULL, issues='[]' WHERE file_id=? AND edited=0", (file_id,))
    keys = TAG_KEYS + EXTRA_KEYS + MBID_KEYS
    conn.execute(f"INSERT OR REPLACE INTO tags_original(file_id,{','.join(keys)}) "
                 f"VALUES(?,{','.join('?' * len(keys))})",
                 (file_id, *(r.tags[k] for k in TAG_KEYS), *(r.extras.get(k) for k in EXTRA_KEYS + MBID_KEYS)))
    # os IDs do arquivo valem também na proposta que já existe (a próxima análise refaz o resto)
    conn.execute(f"UPDATE proposals SET {', '.join(f'{k}=?' for k in MBID_KEYS)} WHERE file_id=? AND edited=0",
                 (*(r.extras.get(k) for k in MBID_KEYS), file_id))
    return "error" if r.error else "scanned"


def scan_file(conn: sqlite3.Connection, path: Path, job_id: int | None) -> str:
    """Um arquivo só (usado nos testes e em casos pontuais)."""
    path = Path(path).resolve()
    st = path.stat()
    row = conn.execute("SELECT id, size, mtime, error, mbids_read FROM files WHERE path=?", (str(path),)).fetchone()
    known = {str(path): tuple(row)} if row else {}
    with conn:
        return save_probe(conn, job_id, probe((path, st.st_size, st.st_mtime), known))
