"""Execução de tarefas longas em background, com estado persistido no SQLite."""
import json
import os
import re
import threading
import time
from pathlib import Path

from mlo import albums, analyze, covers, crosscheck, db, estimate, fingerprint, mb, online, organize, perf, quality, scanner, sound
from mlo.live import LIVE
from mlo.scanner import iter_audio_entries, known_files, now, probe, save_probe


def _log(msg: str) -> None:
    """Vai para o tagwise.log no app instalado (stderr redirecionado em desktop.py)."""
    import sys
    if sys.stderr:
        try:
            print(f"{now()} {msg}", file=sys.stderr, flush=True)
        except Exception:
            pass


def _key(p) -> str:
    return os.path.normcase(str(p)).casefold()


LIVE_STAGES_OF = {"scan": {"tags"}, "sound": {"sound", "quality"}, "identify": {"online", "sound"},
                  "confirm": {"online"}, "albums": {"online"}, "quality": {"quality"},
                  "fingerprint": {"audio", "sound"}, "lyrics": {"lyrics"}, "covers": {"cover"}}


def _live_id(item) -> tuple:
    """(chave, nome) da música no painel “processando agora”."""
    if isinstance(item, dict):
        path = item.get("path") or item.get("src") or ""
        k = item.get("file_id")
        k = item.get("id") if k is None else k
        name = Path(str(path)).name if path else f"{item.get('artist') or ''} – {item.get('title') or ''}".strip(" –")
        return (str(path) if k is None else k), name
    if isinstance(item, (tuple, list)) and item:
        return str(item[0]), Path(str(item[0])).name
    return str(item), str(item)[:80]


NOT_ORGANIZED = "A música não foi organizada"  # letra/capa que ficam porque a música delas não foi


def _reason(err: str) -> str:
    """'SearchError: sem resposta de Deezer' → 'sem resposta de Deezer' (curto, para o painel ao vivo)."""
    msg = re.sub(r"^[A-Za-z_][A-Za-z0-9_.]*(Error|Exception|Disabled): ", "", str(err or "")).strip()
    return msg[:80]


def _short(item) -> str:
    """Nome curto do item para o registro (antes ia a música inteira, com todas as tags)."""
    if isinstance(item, dict):
        return str(item.get("path") or item.get("src") or f"{item.get('artist')} - {item.get('title')}")
    if isinstance(item, (tuple, list)) and item:
        return str(item[0])
    return str(item)[:200]


# pesquisa online: quais músicas entram
SCOPES = {
    "issues": "p.source='local' AND p.confidence < 100",  # com pendências e ainda não encontradas
    "missing": "p.source='local'",                        # todas as não encontradas
    "failed": "p.online_status='failed'",                 # as que não deu para pesquisar
    "all": "1",                                           # todas de novo
    "ids": "1",                                           # só as de params["ids"] ("limpar e buscar de novo")
    # organização automática: todas, menos as com dúvida (som não confirma ou rodada desfeita pelo usuário)
    # varredura da biblioteca: novas, as que falharam e as não encontradas (podem ter entrado nas fontes)
    "check": "COALESCE(p.online_status,'') IN ('','failed','notfound')",
    "auto": "COALESCE(p.online_status,'')!='unsure'",
}
SEARCHABLE = "p.edited=0 AND f.error IS NULL AND p.title IS NOT NULL"
# "faixa 001", "Track-02" sem artista: o nome não diz que música é; fica para o reconhecimento pelo som
GENERIC_TITLE = re.compile(r"^(faixa|track|pista|audio|unknown)[ _-]*\d+$", re.I)
OFFLINE_AFTER = 12  # tantas falhas seguidas = sem internet: para em vez de insistir


class JobRunner:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self._threads: dict[int, threading.Thread] = {}
        self._pause: dict[int, threading.Event] = {}
        self._cancel: dict[int, threading.Event] = {}
        self._lock = threading.Lock()
        self._timers: dict[int, estimate.Timer] = {}
        # quadro “movendo agora” da organização/desfazer: tarefa -> {id da operação: início} (só em memória)
        self._moving: dict[int, dict[int, float]] = {}

    def moving(self, job_id: int) -> dict[int, float]:
        """Operações que estão sendo movidas/copiadas neste instante (id -> quando começou)."""
        return dict(self._moving.get(job_id) or {})

    def timer(self, job_id: int) -> estimate.Timer | None:
        return self._timers.get(job_id)

    def _conn(self):
        return db.connect(self.db_path)

    def _set(self, conn, job_id: int, **fields) -> None:
        fields["updated_at"] = now()
        t = self._timers.get(job_id)
        if t:
            fields["elapsed"] = t.elapsed()
        cols = ", ".join(f"{k}=?" for k in fields)
        with conn:
            conn.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))

    def get(self, job_id: int) -> dict | None:
        c = self._conn()
        try:
            row = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return dict(row) if row else None
        finally:
            c.close()

    def list_jobs(self, limit: int = 10) -> list[dict]:
        c = self._conn()
        try:
            return [dict(r) for r in c.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]
        finally:
            c.close()

    def _create(self, kind: str, roots: list, params: dict | None = None) -> int:
        c = self._conn()
        try:
            with c:
                return c.execute(
                    "INSERT INTO jobs(kind,status,roots,params,created_at,updated_at) VALUES(?,'queued',?,?,?,?)",
                    (kind, json.dumps([str(r) for r in roots], ensure_ascii=False),
                     json.dumps(params or {}, ensure_ascii=False), now(), now())).lastrowid
        finally:
            c.close()

    def start_scan(self, roots: list[Path]) -> int:
        job_id = self._create("scan", roots, {"remote": any(organize.is_remote(Path(r)) for r in roots)})
        self._launch(job_id)
        return job_id

    def start_organize(self, scan_job: int, dest: str, pattern: str, mode: str,
                       write_tags: bool, skip_dups: bool, images: bool = False, lyrics: bool = False,
                       include_unsure: bool = False, file_ids: set[int] | None = None,
                       replace_dir: str | None = None, check: int | None = None) -> int:
        c = self._conn()
        try:
            plan = organize.build_plan(c, scan_job, dest, pattern, skip_dups, images, lyrics, mode,
                                       include_unsure, file_ids, replace_dir=replace_dir)
            job_id = self._create("organize", [dest], {"scan_job": scan_job, "pattern": pattern,
                                                      "mode": mode, "write_tags": write_tags,
                                                      "images": images, "lyrics": lyrics,
                                                      "remote": organize.is_remote(Path(dest)),
                                                      **({"check": check} if check else {})})
            with c:
                c.executemany(
                    "INSERT INTO operations(job_id,file_id,src,dst,mode,write_tags) VALUES(?,?,?,?,?,?)",
                    [(job_id, p["file_id"], p["src"], p["dst"], mode, int(write_tags))
                     for p in plan if p["status"] in ("ok", "warn")
                     or (p.get("same") and mode == "move" and write_tags)])  # no lugar: só tags
        finally:
            c.close()
        self._launch(job_id)
        return job_id

    def start_retag(self, scan_job: int, file_ids: set[int], fill: bool, check: int) -> int:
        """Corrige as tags sem mudar o arquivo de lugar (dá para desfazer). fill = só completa as vazias."""
        c = self._conn()
        try:
            rows = [(r["id"], r["path"]) for r in c.execute("SELECT id, path FROM files WHERE job_id=? ORDER BY path",
                                                            (scan_job,)) if r["id"] in file_ids]
            roots = json.loads((self.get(scan_job) or {}).get("roots") or "[]")
            job_id = self._create("organize", roots, {"scan_job": scan_job, "pattern": "tags", "mode": "tags",
                                                      "write_tags": True, "images": False, "lyrics": False,
                                                      "fill": fill, "check": check,
                                                      "remote": any(organize.is_remote(Path(r)) for r in roots)})
            with c:
                c.executemany("INSERT INTO operations(job_id,file_id,src,dst,mode,write_tags) VALUES(?,?,?,?,'move',1)",
                              [(job_id, i, p, p) for i, p in rows])
        finally:
            c.close()
        self._launch(job_id)
        return job_id

    def start_dedupe(self, scan_job: int) -> int | None:
        """Move as duplicatas (e a letra .lrc/.txt delas) para <pasta analisada>/_Duplicadas, mantendo o
        caminho. Nada é apagado e dá para desfazer como uma organização."""
        c = self._conn()
        try:
            analyze.analyze_job(c, scan_job)  # refaz a conta com o que já se sabe (som, pesquisa)
            c.commit()
            roots = self._scan_roots(scan_job)
            ops = []
            for r in c.execute("SELECT f.id, f.path FROM files f JOIN proposals p ON p.file_id=f.id "
                               "WHERE f.job_id=? AND p.dup_of IS NOT NULL ORDER BY f.path", (scan_job,)):
                src = Path(r["path"])
                root = next((x for x in roots if organize.inside(src, x)), None)
                if root is None or not src.exists():
                    continue
                dst = root / scanner.special_name("dup", root) / Path(*src.parts[len(root.parts):])
                ops.append((r["id"], str(src), str(dst)))
                for ext in (".lrc", ".txt"):
                    side = src.with_suffix(ext)
                    if side.exists():
                        ops.append((None, str(side), str(dst.with_suffix(ext))))
            if not ops:
                return None
            dest = str(roots[0])
            job_id = self._create("organize", [dest], {"scan_job": scan_job, "pattern": "dedupe", "mode": "move",
                                                      "write_tags": False, "images": False, "lyrics": False,
                                                      "dedupe": True, "remote": organize.is_remote(Path(dest))})
            with c:
                c.executemany("INSERT INTO operations(job_id,file_id,src,dst,mode,write_tags) "
                              "VALUES(?,?,?,?,'move',0)", [(job_id, *o) for o in ops])
        finally:
            c.close()
        self._launch(job_id)
        return job_id

    def _scan_roots(self, scan_job: int) -> list[Path]:
        """Pastas da análise, como foram digitadas e resolvidas."""
        roots = []
        for r in json.loads((self.get(scan_job) or {}).get("roots") or "[]"):
            roots.append(Path(r))
            try:  # Z: (unidade mapeada) e o caminho de rede do NAS são a mesma pasta: a análise guarda o caminho de rede
                roots.append(Path(r).resolve())
            except OSError:
                pass
        return roots

    @staticmethod
    def _folder_images(c, scan_job: int, ops: list, cache, taken: set) -> list:
        """Capa da pasta vai junto quando todas as músicas da pasta saem (senão ficava sozinha na _MOVER e a
        pasta nunca esvaziava); se alguma música fica, a capa fica com ela."""
        from mlo.scanner import AUDIO_EXTS
        leaving: dict[str, Path] = {}  # pasta de origem → pasta de destino da primeira música
        moved = {_key(Path(src)) for fid, src, dst in ops if fid}
        for fid, src, dst in ops:
            if fid:
                leaving.setdefault(str(Path(src).parent), Path(dst).parent)
        out = []
        for d, target in leaving.items():
            names = cache.files(d).values()
            if any(Path(n).suffix.lower() in AUDIO_EXTS and _key(Path(d) / n) not in moved for n in names):
                continue  # outra música fica nesta pasta: a capa também
            for n in sorted(names):
                if Path(n).suffix.lower() in organize.IMAGE_EXTS and not n.startswith("._"):
                    dst, _ = organize._free(target / n, taken, cache)
                    taken.add(os.path.normcase(str(dst)))
                    out.append((None, str(Path(d) / n), str(dst)))
        return out

    def start_move_to(self, scan_job: int, file_ids: set[int], dest_dir: str, gone: str | None = None) -> int | None:
        """Move as músicas escolhidas (e a letra .lrc/.txt delas) para dest_dir, mantendo o caminho dentro da
        pasta analisada (nome repetido é numerado). Sem gravar tags; dá para desfazer como uma organização.
        Usado pela organização automática para levar o que tem dúvida para <vigiada>/_Revisar."""
        c = self._conn()
        try:
            roots = self._scan_roots(scan_job)
            cache, taken, ops, seen = organize.DirCache(), set(), [], set()
            for r in c.execute("SELECT id, path FROM files WHERE job_id=? ORDER BY path", (scan_job,)):
                if r["id"] not in file_ids:
                    continue
                src = Path(r["path"])
                root = next((x for x in roots if organize.inside(src, x)), None)
                if root is None or not src.exists():
                    continue
                dst, _ = organize._free(Path(dest_dir) / Path(*src.parts[len(root.parts):]), taken, cache)
                taken.add(os.path.normcase(str(dst)))
                ops.append((r["id"], str(src), str(dst)))
                # letra com o mesmo nome, sem diferenciar maiúsculas (X.LRC no NAS); uma vez só se X.flac e
                # X.mp3 dividem a mesma
                names = {k.casefold(): v for k, v in cache.files(src.parent).items()}
                for ext in organize.LYRIC_EXTS:
                    real = names.get((src.stem + ext).casefold())
                    side = src.parent / real if real else None
                    if side and _key(side) not in seen:
                        seen.add(_key(side))
                        ops.append((None, str(side), str(dst.with_suffix(Path(real).suffix))))
            ops += self._folder_images(c, scan_job, ops, cache, taken)
            if not ops:
                return None
            job_id = self._create("organize", [dest_dir], {"scan_job": scan_job, "pattern": "move_to", "mode": "move",
                                                          "write_tags": False, "images": False, "lyrics": False,
                                                          "move_to": True, "remote": organize.is_remote(Path(dest_dir)),
                                                          **({"gone": gone} if gone else {})})
            with c:
                c.executemany("INSERT INTO operations(job_id,file_id,src,dst,mode,write_tags) "
                              "VALUES(?,?,?,?,'move',0)", [(job_id, *o) for o in ops])
        finally:
            c.close()
        self._launch(job_id)
        return job_id

    def start_undo(self, organize_job: int, op_ids: list[int] | None = None) -> int:
        job_id = self._create("undo", [], {"of": organize_job, **({"op_ids": op_ids} if op_ids is not None else {})})
        self._launch(job_id)
        return job_id

    def start_restore(self, gone_job: int, file_ids: set[int]) -> int | None:
        """Traz de volta só as músicas escolhidas (e a letra delas) de um mover (descarte/lixeira)."""
        c = self._conn()
        try:
            ops = self._ops(c, gone_job, "done")
        finally:
            c.close()
        songs = [o for o in ops if o.get("file_id") in file_ids]
        stems = {(os.path.normcase(str(Path(o["src"]).parent)), Path(o["src"]).stem.casefold()) for o in songs}
        pick = [o["id"] for o in ops if o in songs or (
            not o.get("file_id") and (os.path.normcase(str(Path(o["src"]).parent)), Path(o["src"]).stem.casefold()) in stems)]
        if not pick:
            return None
        return self.start_undo(gone_job, pick)

    def start_identify(self, scan_job: int, only_issues: bool = True, fast: bool = False,
                       scope: str | None = None) -> int:
        scope = scope if scope in SCOPES else ("issues" if only_issues else "missing")
        job_id = self._create("identify", [], {"scan_job": scan_job, "scope": scope, "fast": fast})
        self._launch(job_id)
        return job_id

    def start_fresh(self, scan_job: int, file_ids: set[int]) -> int:
        """"Limpar e buscar de novo": esquece tudo das músicas (proposta, achado online, capa, letra, edição,
        som) e identifica do zero, ignorando as tags do arquivo. O arquivo em disco não muda."""
        ids = sorted(int(i) for i in file_ids)
        c = self._conn()
        try:
            q = ",".join("?" * len(ids)) or "NULL"
            with c:
                ids = [r[0] for r in c.execute(f"SELECT id FROM files WHERE job_id=? AND id IN ({q})", (scan_job, *ids))]
                q = ",".join("?" * len(ids)) or "NULL"
                c.execute(f"UPDATE files SET fresh=1, sound=NULL WHERE id IN ({q})", ids)
                c.execute(f"DELETE FROM proposals WHERE file_id IN ({q})", ids)
            analyze.analyze_job(c, scan_job)
            c.commit()
        finally:
            c.close()
        job_id = self._create("identify", [], {"scan_job": scan_job, "scope": "ids", "fast": False, "ids": ids})
        self._launch(job_id)
        return job_id

    def _fresh_done(self, c, params: dict, recognize: bool = True) -> None:
        """Fim da busca do zero: o que não foi achado fica com as tags do arquivo (nunca em branco) e "Revisar"."""
        ids = [int(i) for i in params.get("ids") or []]
        if not ids:
            return
        q = ",".join("?" * len(ids))
        note = "Não encontrada do zero: mantidas as tags do arquivo"
        keys = ("title", "artist", "album", "albumartist", "date", "tracknumber", "discnumber", "genre")
        with c:
            for p in c.execute(f"SELECT p.*, f.error FROM proposals p JOIN files f ON f.id=p.file_id "
                               f"WHERE p.file_id IN ({q}) AND p.source='local' AND p.edited=0 AND f.error IS NULL", ids).fetchall():
                t = c.execute("SELECT * FROM tags_original WHERE file_id=?", (p["file_id"],)).fetchone()
                if t is None:
                    continue
                fill = {k: t[k] for k in keys if not p[k] and t[k]}
                try:
                    issues = json.loads(p["issues"] or "[]")
                except ValueError:
                    issues = []
                if note not in issues:
                    issues.append(note)
                sets = {**fill, "confidence": 60, "issues": json.dumps(issues, ensure_ascii=False)}
                c.execute(f"UPDATE proposals SET {', '.join(f'{k}=?' for k in sets)} WHERE file_id=?",
                          (*sets.values(), p["file_id"]))
            c.execute(f"UPDATE files SET fresh=0 WHERE id IN ({q})", ids)
        if recognize and online.KEYS.get("acoustid_key") and fingerprint.fpcalc_path():
            self.start_simple("fingerprint", params["scan_job"])

    def start_confirm(self, scan_job: int) -> int:
        job_id = self._create("confirm", [], {"scan_job": scan_job})
        self._launch(job_id)
        return job_id

    def start_simple(self, kind: str, scan_job: int, **params) -> int:
        """Tarefas de análise extra sobre uma análise: albums, quality, fingerprint, lyrics."""
        scan = self.get(scan_job) or {}
        params["remote"] = any(organize.is_remote(Path(r)) for r in json.loads(scan.get("roots") or "[]"))
        job_id = self._create(kind, [], {"scan_job": scan_job, **params})
        self._launch(job_id)
        return job_id

    def start_covers(self, scan_job: int) -> int:
        job_id = self._create("covers", [], {"scan_job": scan_job})
        self._launch(job_id)
        return job_id

    def _launch(self, job_id: int) -> None:
        self._pause[job_id] = threading.Event()
        self._cancel[job_id] = threading.Event()
        self._timers[job_id] = estimate.Timer((self.get(job_id) or {}).get("elapsed") or 0)
        t = threading.Thread(target=self._run, args=(job_id,), daemon=True)
        self._threads[job_id] = t
        t.start()

    def _loop(self, c, job_id: int, items: list, work) -> bool:
        """Processa itens respeitando pausar/cancelar. Devolve False se cancelado."""
        self._set(c, job_id, total=len(items), done=0, errors=0, message=None)
        done = errors = 0
        self._timers[job_id].mark(0)
        for item in items:
            while self._pause[job_id].is_set() and not self._cancel[job_id].is_set():
                self._cancel[job_id].wait(0.2)
            if self._cancel[job_id].is_set():
                self._set(c, job_id, status="cancelled")
                return False
            try:
                if work(item) == "error":
                    errors += 1
            except Exception as e:  # um item problemático não pode parar a tarefa
                errors += 1
                self._set(c, job_id, message=f"Erro: {type(e).__name__}: {e}")
                _log(f"tarefa {job_id}: {_short(item)}: {type(e).__name__}: {e}")
            done += 1
            self._timers[job_id].mark(done)
            self._set(c, job_id, done=done, errors=errors)
        return True

    def _gate(self, job_id: int) -> str:
        if self._cancel[job_id].is_set():
            return "stop"
        return "wait" if self._pause[job_id].is_set() else "go"

    def _ploop(self, c, job_id: int, items: list, fetch, save, n_workers: int, *,
               stage: str | None = None, scan: int | None = None, keyname=None) -> bool:
        """Como _loop, mas fetch(item) roda em paralelo (rede/disco/CPU) e save(item, resultado)
        grava no banco numa thread só. Limita o uso do computador a ~90% (perf.Guard).
        O banco é gravado em lotes (a cada ~0,3 s), não um commit por arquivo.
        Com stage, informa ao painel “processando agora” (LIVE, só em memória) a etapa de cada item."""
        live = stage is not None and scan is not None
        if live:
            ident = keyname or _live_id
            inner = fetch

            def fetch(item):
                try:
                    k, name = ident(item)
                    LIVE.begin(scan, k, name, stage)
                except Exception:  # o painel nunca quebra a busca
                    pass
                return inner(item)
        self._set(c, job_id, total=len(items), done=0, errors=0, message=None)
        done = errors = 0
        last = time.monotonic()
        self._timers[job_id].mark(0)
        for item, res, err in perf.pmap(items, fetch, n_workers, lambda: self._gate(job_id)):
            state = "ok"
            try:
                if err is not None:
                    raise err
                if save(item, res) == "error":
                    errors += 1
                    state = "bad"
            except Exception as e:  # um item problemático não pode parar a tarefa
                errors += 1
                state = "bad"
                c.execute("UPDATE jobs SET message=? WHERE id=?", (f"Erro: {type(e).__name__}: {e}", job_id))
                _log(f"tarefa {job_id}: {_short(item)}: {type(e).__name__}: {e}")
            if live:
                try:
                    k, _n = ident(item)
                    LIVE.settle(scan, k, stage, state)
                    LIVE.finish(scan, k)
                except Exception:  # o painel nunca derruba a tarefa
                    pass
            done += 1
            self._timers[job_id].mark(done)
            if time.monotonic() - last > 0.3:
                self._set(c, job_id, done=done, errors=errors)  # também grava o lote pendente
                last = time.monotonic()
        self._set(c, job_id, done=done, errors=errors)
        if self._cancel[job_id].is_set():
            self._set(c, job_id, status="cancelled")
            return False
        return True

    def _run(self, job_id: int) -> None:
        c = self._conn()
        params: dict = {}
        fresh_done = False
        try:
            job = self.get(job_id)
            params = json.loads(job.get("params") or "{}")
            self._set(c, job_id, status="running", message="Preparando...")
            ok = getattr(self, f"_run_{job['kind']}")(c, job_id, job, params)
            if ok:
                self._set(c, job_id, status="completed")
                if job["kind"] == "scan":
                    self._auto_sound(job_id)
                elif job["kind"] == "identify":
                    if params.get("scope") == "ids":
                        fresh_done = True
                        self._fresh_done(c, params)
                    if params.get("scope") != "check":  # capa e letra da biblioteca inteira levariam horas
                        self._auto_extras(params["scan_job"])
        except Exception as e:
            msg = str(e) if isinstance(e, online.SearchError) else f"{type(e).__name__}: {e}"
            self._set(c, job_id, status="failed", message=msg[:1].upper() + msg[1:])
            _log(f"tarefa {job_id} falhou: {type(e).__name__}: {e}")
        finally:
            self._timers[job_id].pause()
            self._moving.pop(job_id, None)
            try:  # terminou, parou ou falhou: nada fica "rodando" para sempre no painel
                sc = job_id if job["kind"] == "scan" else params.get("scan_job")
                if sc:
                    LIVE.end(sc, LIVE_STAGES_OF.get(job["kind"], set()))
            except Exception:
                pass
            if (not fresh_done and params.get("scope") == "ids" and params.get("ids")
                    and (self.get(job_id) or {}).get("status") in ("failed", "cancelled")):
                try:  # "limpar e buscar de novo" que falhou ou foi cancelado: nada fica em branco
                    self._fresh_done(c, params, recognize=False)
                except Exception as e:
                    _log(f"tarefa {job_id}: {type(e).__name__}: {e}")
            c.close()

    def _run_scan(self, c, job_id, job, params) -> bool:
        roots = [Path(r).resolve() for r in json.loads(job["roots"])]
        self._set(c, job_id, message="Contando arquivos...")
        entries = list(iter_audio_entries(roots, self.skip_dirs()))
        known = known_files(c)
        remote = any(organize.is_remote(r) for r in roots)
        if not self._ploop(c, job_id, entries, lambda e: probe(e, known),
                           lambda e, res: save_probe(c, job_id, res), perf.workers(remote),
                           stage="tags", scan=job_id):
            return False
        self._set(c, job_id, message="Analisando tags, nomes e pastas...")
        analyze.analyze_job(c, job_id)
        self._set(c, job_id, message=None)
        return True

    def _auto_sound(self, scan_job: int) -> None:
        """Etapa 2: qualidade e impressão digital, sozinha, em segundo plano. Só o que ainda falta."""
        c = self._conn()
        try:
            todo = c.execute("SELECT 1 FROM files WHERE job_id=? AND error IS NULL AND "
                             "(sound IS NULL OR quality IS NULL)", (scan_job,)).fetchone()
        finally:
            c.close()
        if todo and fingerprint.fpcalc_path():
            self.start_simple("sound", scan_job)

    auto_extras_on = staticmethod(lambda: False)  # o app liga conforme as Configurações
    skip_dirs = staticmethod(lambda: [])  # pastas de descarte/lixeira configuradas: não entram nas análises

    def _auto_extras(self, scan_job: int) -> None:
        """Depois da pesquisa online: capa e letra sozinhas, em segundo plano."""
        if not self.auto_extras_on():
            return
        active = {j["kind"] for j in self.list_jobs(1000) if j["status"] in ("running", "paused", "queued")
                  and json.loads(j["params"] or "{}").get("scan_job") == scan_job}
        if "covers" not in active:
            self.start_covers(scan_job)
        if "lyrics" not in active:
            self.start_simple("lyrics", scan_job, auto=True)

    def lyrics_for(self, file_id: int) -> None:
        """Letra de uma música só, sem travar a tela (depois de “Usar este”)."""
        if not self.auto_extras_on():
            return

        def run():
            c = self._conn()
            try:
                r = c.execute("SELECT p.*, f.path, f.duration FROM proposals p JOIN files f ON f.id=p.file_id "
                              "WHERE p.file_id=?", (file_id,)).fetchone()
                if not r or any(Path(r["path"]).with_suffix(e).exists() for e in organize.LYRIC_EXTS):
                    return
                text = online.find_lyrics(dict(r), r["duration"])
                with c:
                    c.execute("UPDATE proposals SET lyrics=?, lyrics_status=? WHERE file_id=? AND title IS ? "
                              "AND artist IS ?", (text, None if text else "notfound", file_id, r["title"], r["artist"]))
            except Exception as e:
                _log(f"letra da música {file_id}: {type(e).__name__}: {e}")
            finally:
                c.close()
        threading.Thread(target=run, daemon=True).start()

    def _stop_sound(self, kinds=("sound",)) -> None:
        """Mover um arquivo aberto falha no Windows: para a leitura do som antes (dá para retomar)."""
        for j in self.list_jobs(1000):
            if j["kind"] in kinds and j["status"] in ("running", "paused", "queued"):
                self.cancel(j["id"])
                self.wait(j["id"], 330)

    def _run_sound(self, c, job_id, job, params) -> bool:
        rows = self._rows(c, "SELECT id, path, ext, size, mtime, bitrate, samplerate, bits, channels, quality, "
                             "sound IS NULL AS need FROM files WHERE job_id=? AND error IS NULL AND "
                             "(sound IS NULL OR quality IS NULL)", params["scan_job"])
        bad = [0]

        def fetch(r):
            p = Path(r["path"])
            p.stat()  # sumiu ou o NAS caiu: erro, mas tenta de novo na próxima vez
            fp = q = None
            if r["need"]:
                try:
                    fp = sound.raw(p)
                except RuntimeError:
                    fp = b""  # áudio ilegível: não insiste até o arquivo mudar
            if r["quality"] is None:
                q = quality.check(p, r["ext"], {k: r[k] for k in ("bitrate", "samplerate", "bits", "channels")})
            st = p.stat()
            if (st.st_size, st.st_mtime) != (r["size"], r["mtime"]):
                raise OSError("o arquivo mudou; analise a pasta de novo")
            return fp, q

        def save(r, res):
            fp, q = res
            same = "id=? AND size=? AND mtime=?"
            ident = (r["id"], r["size"], r["mtime"])
            if fp is not None:
                c.execute(f"UPDATE files SET sound=? WHERE {same}", (fp, *ident))
            if q:
                iss, cut, info = q
                c.execute("UPDATE files SET quality=?, cutoff=?, bitrate=?, samplerate=?, bits=?, channels=? "
                          f"WHERE {same}",
                          (json.dumps(iss, ensure_ascii=False), cut, info.get("bitrate"), info.get("samplerate"),
                           info.get("bits"), info.get("channels"), *ident))
                bad[0] += 1 if iss else 0

        first = rows[0]["path"] if rows else "."
        n = perf.workers(organize.is_remote(Path(first)), "cpu", perf.spinning_disk(first))
        ok = self._ploop(c, job_id, rows, fetch, save, n, stage="sound", scan=params["scan_job"])
        if ok:
            self._set(c, job_id, message="Comparando o som das músicas entre si...")
            try:
                twins = self._crosscheck(c, params["scan_job"])
            except Exception as e:  # é um aviso a mais: não pode derrubar a etapa
                twins = 0
                _log(f"tarefa {job_id}: comparação do som: {type(e).__name__}: {e}")
            self._set(c, job_id, message=f"Som e qualidade lidos em {len(rows)} músicas · {bad[0]} com alerta "
                                         "de qualidade. A pesquisa online agora confere pelo som."
                                         + (f" · {twins} com o mesmo som de outra música" if twins else ""))
        return ok

    def _crosscheck(self, c, scan_job: int) -> int:
        """Mesmo som, nomes diferentes: avisa nas músicas desta análise (comparadas com tudo que já foi lido).
        Não vale para o que já foi confirmado pelo som ou editado pelo usuário. Devolve quantas têm o aviso."""
        rows, found = self.twins(c, scan_job)
        n = 0
        with c:
            for i, r in rows.items():
                if r["job_id"] != scan_job:
                    continue
                old = json.loads(r["issues"] or "[]")
                new = [x for x in old if not x.startswith(crosscheck.NOTE)]
                sure = r["edited"] or r["source"] == "acoustid" or "Som confirmado" in new or \
                    any(x.startswith("Confirmado") and "AcoustID" in x for x in new)
                flag = i in found and not sure
                if flag:
                    new.append(crosscheck.note(found[i][0]))
                    n += 1
                if new == old:
                    continue
                c.execute("UPDATE proposals SET issues=?, confidence=CASE WHEN ? THEN MIN(confidence,60) ELSE confidence END, "
                          "online_status=CASE WHEN ? AND online_status='found' THEN 'unsure' ELSE online_status END "
                          "WHERE file_id=?", (json.dumps(new, ensure_ascii=False), flag, flag, i))
        return n

    def twins(self, c, scan_job: int) -> tuple[dict[int, dict], dict[int, list[dict]]]:
        """(músicas com som lido, id → as outras com o mesmo som e outro nome)."""
        import numpy as np
        c.commit()
        rows = {r["id"]: r for r in self._rows(
            c, "SELECT f.id, f.path, f.job_id, f.sound, p.title, p.artist, p.albumartist, p.issues, p.source, p.edited, "
               "p.online_status FROM files f JOIN proposals p ON p.file_id=f.id WHERE f.error IS NULL "
               "AND COALESCE(f.gone,'')='' AND length(f.sound) >= ?", crosscheck.MIN_ITEMS * 4)}
        prints = {i: np.frombuffer(r.pop("sound"), np.uint32) for i, r in rows.items()}
        mine = {i for i, r in rows.items() if r["job_id"] == scan_job}
        pairs = crosscheck.same_sound(prints, mine if len(mine) < len(rows) else None)
        alive: dict[int, bool] = {}

        def exists(i):  # linha antiga de um arquivo que já saiu do lugar não acusa ninguém
            if i not in mine and i not in alive:
                alive[i] = os.path.exists(rows[i]["path"])
            return i in mine or alive[i]
        pairs = [(a, b) for a, b in pairs if exists(a) and exists(b)]
        return rows, crosscheck.suspects(rows, pairs)

    def _song(self, r: dict) -> bytes | None:
        """Impressão da música: a guardada, ou calculada na hora se a etapa 2 ainda não chegou nela."""
        c = self._conn()
        try:
            f = c.execute("SELECT sound, size, mtime FROM files WHERE id=?", (r["file_id"],)).fetchone()
        finally:
            c.close()
        if f is None or f["sound"] is not None:
            return (f["sound"] or None) if f else None
        try:
            st = Path(r["path"]).stat()
            fp = sound.raw(Path(r["path"]))
        except Exception:
            return None
        if (st.st_size, st.st_mtime) == (f["size"], f["mtime"]):
            r["_new_sound"] = fp
        return fp

    def _ops(self, c, job_id, status="pending"):
        return [dict(r) for r in c.execute(
            "SELECT * FROM operations WHERE job_id=? AND status=? ORDER BY id", (job_id, status))]

    def _mark(self, c, op_id, status, error):
        with c:
            c.execute("UPDATE operations SET status=?, error=? WHERE id=?", (status, error, op_id))

    def _run_organize(self, c, job_id, job, params) -> bool:
        # músicas primeiro: os outros arquivos (capa, .lrc) esperam as músicas terminarem; se ocupassem
        # todas as threads antes das últimas músicas entrarem, a tarefa travava para sempre
        ops = sorted(self._ops(c, job_id),  # músicas antes de tudo (letra do LRCLIB também tem file_id)
                     key=lambda op: not (op.get("file_id") and not op["src"].startswith(organize.LRCLIB)))
        props ={r["file_id"]: dict(r) for r in c.execute(
            "SELECT p.* FROM proposals p JOIN operations o ON o.file_id=p.file_id WHERE o.job_id=?", (job_id,))}
        if params.get("fill"):  # varredura da biblioteca: nas antigas só entra o que está vazio
            for t in self._rows(c, "SELECT t.* FROM tags_original t JOIN operations o ON o.file_id=t.file_id "
                                   "WHERE o.job_id=?", job_id):
                p = props.get(t["file_id"])
                if p:
                    props[t["file_id"]] = {"cover": p["cover"], **{
                        k: p[k] for k in organize.FILL_KEYS if not t[k] or k in ("title", "artist", "album", "albumartist")
                        and analyze.is_unknown(t[k])}}
        emptied: set[str] = set()
        if params.get("mode") == "move":
            self._stop_sound()

        # letra e imagem da pasta vão com as músicas: só saem depois que todas terminarem, e só se a música
        # delas foi organizada (senão a letra ia sozinha para a biblioteca e a música ficava para trás)
        def is_song(op) -> bool:
            return bool(op.get("file_id")) and not op["src"].startswith(organize.LRCLIB)

        songs_left = [sum(1 for op in ops if is_song(op))]
        songs_lock, songs_done = threading.Lock(), threading.Event()
        if not songs_left[0]:
            songs_done.set()
        ok_ids: set[int] = set()        # músicas que chegaram
        ok_stems: set[str] = set()      # origem sem extensão delas (a letra tem o mesmo nome na mesma pasta)
        ok_dirs: set[str] = set()       # pastas de destino que receberam música
        ok_dst_stems: set[str] = set()  # destino sem extensão: a versão com perda trocada só sai se a nova chegou
        songs_in_plan = songs_left[0] > 0
        song_ids = {op["file_id"] for op in ops if is_song(op)}  # letra baixada de música que já está no lugar

        def follows_song(op) -> bool:
            if not songs_in_plan:
                return True  # tarefa só de extras (ex.: "Tentar de novo" de uma letra): segue como antes
            dst = Path(op["dst"])
            if op["src"].startswith(organize.LRCLIB):
                return op.get("file_id") not in song_ids or op.get("file_id") in ok_ids
            if Path(op["src"]).suffix.lower() in organize.LYRIC_EXTS:
                return organize._same_name(Path(op["src"]).with_suffix("")) in ok_stems
            if Path(op["src"]).suffix.lower() in scanner.AUDIO_EXTS:  # a versão antiga trocada pela sem perda
                return organize._same_name(Path(op["src"]).with_suffix("")) in ok_dst_stems
            return organize._same_name(dst.parent) in ok_dirs

        def fetch(op):
            if not is_song(op):
                songs_done.wait()
                if not follows_song(op):
                    return "error", NOT_ORGANIZED
                return work(op)
            try:
                res = work(op)
                if res[0] == "done":
                    with songs_lock:
                        ok_ids.add(op["file_id"])
                        ok_stems.add(organize._same_name(Path(op["src"]).with_suffix("")))
                        ok_dirs.add(organize._same_name(Path(op["dst"]).parent))
                        ok_dst_stems.add(organize._same_name(Path(op["dst"]).with_suffix("")))
                return res
            finally:
                with songs_lock:
                    songs_left[0] -= 1
                    if songs_left[0] <= 0:
                        songs_done.set()

        moving = self._moving.setdefault(job_id, {})

        def work(op):  # em paralelo: mover/copiar/gravar tags
            lyr = op["src"].startswith(organize.LRCLIB)
            row = props.get(op["file_id"]) if op.get("file_id") and (op["write_tags"] or lyr) else None
            moving[op["id"]] = time.time()
            try:
                return organize.execute_op(None, op, row=row, cleanup=False)
            except Exception as e:  # marca como erro (antes ficava pendente e a tarefa dizia "Concluído")
                return "error", f"{type(e).__name__}: {e}"
            finally:
                moving.pop(op["id"], None)

        def save(op, res):
            status, msg = res
            c.execute("UPDATE operations SET status=?, error=?, backup=? WHERE id=?",
                      (status, msg, op.get("backup"), op["id"]))
            if status == "error" or msg:
                _log(f"tarefa {job_id}: {op['src']} -> {op['dst']}: {msg}")
            if status == "done" and params.get("check") and is_song(op):
                self._follow(c, op, props.get(op["file_id"]) if op["write_tags"]
                             and not str(msg or "").startswith("tags não gravadas") else None)
            if msg == organize.SOURCE_GONE:
                emptied.add(str(Path(op["src"]).parent))  # o arquivo sumiu: a pasta pode ter ficado vazia
            if status == "done" and op["mode"] == "move":
                emptied.add(str(Path(op["src"]).parent))
                if params.get("gone") and op.get("file_id"):  # descarte/lixeira: a música sai da lista de organizáveis
                    c.execute("UPDATE files SET gone=?, gone_job=? WHERE id=?", (params["gone"], job_id, op["file_id"]))
            return "error" if status == "error" else "ok"

        dest = json.loads(job["roots"] or "[]")
        remote = bool(dest) and organize.is_remote(Path(dest[0]))
        ok = self._ploop(c, job_id, ops, fetch, save, 8 if remote else 4)
        # pastas antigas vazias: só no fim (em paralelo, uma thread podia apagar a pasta que outra ia usar);
        # nunca a pasta analisada nem acima dela
        stop = self._scan_roots(params["scan_job"]) if params.get("scan_job") else []
        for d in sorted(emptied, key=len, reverse=True):
            organize._remove_empty_parents(Path(d), stop_at=stop)
        bad = c.execute("SELECT COUNT(*) FROM operations WHERE job_id=? AND status='error'", (job_id,)).fetchone()[0]
        if ok and bad:
            self._set(c, job_id, message=f"{bad} arquivo(s) não foram organizados. Use “Tentar de novo” abaixo.")
        return ok

    @staticmethod
    def _follow(c, op: dict, row: dict | None) -> None:
        """Varredura da biblioteca: a música mudada pelo app continua conhecida (som, identificação), para a
        próxima varredura não a tratar como nova."""
        try:
            st = Path(op["dst"]).stat()
        except OSError:
            return
        if op["src"] != op["dst"]:  # sobra de um arquivo que já esteve nesse caminho
            old = c.execute("SELECT id FROM files WHERE path=? AND id!=?", (op["dst"], op["file_id"])).fetchone()
            if old:
                c.execute("DELETE FROM files WHERE id=?", (old[0],))
        c.execute("UPDATE files SET path=?, size=?, mtime=? WHERE id=?",
                  (op["dst"], st.st_size, st.st_mtime, op["file_id"]))
        new = {k: row[k] for k in organize.FILL_KEYS if (row or {}).get(k)}
        if new:
            c.execute(f"UPDATE tags_original SET {', '.join(f'{k}=?' for k in new)} WHERE file_id=?",
                      (*new.values(), op["file_id"]))

    def _run_undo(self, c, job_id, job, params) -> bool:
        of = params["of"]
        self._stop_sound()
        # a limpeza de pastas vazias não sai do destino da organização (nem da pasta analisada)
        org = self.get(of) or {}
        stop = []
        for r in json.loads(org.get("roots") or "[]"):
            stop.append(Path(r))
            try:
                stop.append(Path(r).resolve())
            except OSError:
                pass
        scan_job = json.loads(org.get("params") or "{}").get("scan_job")
        if scan_job:
            stop += self._scan_roots(scan_job)
        # desfez a organização de uma rodada automática: as músicas voltam para a pasta vigiada e a
        # identificação delas deixa de valer como certa (a próxima rodada as manda para _Revisar)
        from_auto = c.execute("SELECT 1 FROM auto_runs WHERE organize_job=?", (of,)).fetchone() is not None

        from_check = json.loads(org.get("params") or "{}").get("check")

        moving = self._moving.setdefault(job_id, {})

        def work(op):
            moving[op["id"]] = time.time()
            try:
                status, msg = organize.undo_op(op, c, stop_at=stop)
            finally:
                moving.pop(op["id"], None)
            self._mark(c, op["id"], status if status != "error" else "done", msg)
            if status == "undone" and op.get("file_id"):
                c.execute("UPDATE files SET gone=NULL, gone_job=NULL WHERE id=? AND gone_job=?", (op["file_id"], of))
            if from_auto and status == "undone" and op.get("file_id"):
                c.execute("UPDATE proposals SET online_status='unsure' WHERE file_id=?", (op["file_id"],))
            if from_check and status == "undone" and op.get("file_id"):  # desfeito = deixar como está
                back = {**op, "src": op["dst"], "dst": op["src"]}
                self._follow(c, back, None)
                c.execute("UPDATE files SET size=NULL WHERE id=?", (op["file_id"],))  # as tags voltaram: ler de novo
                c.execute("INSERT OR IGNORE INTO check_kept(path,kind) VALUES(?,?)",
                          (op["src"], "tags" if op["src"] == op["dst"] else "moves"))
                c.commit()
            return "error" if status == "error" else "ok"
        todo = list(reversed(self._ops(c, of, "done")))
        if params.get("op_ids") is not None:  # trazer de volta só algumas músicas
            keep = set(params["op_ids"])
            todo = [o for o in todo if o["id"] in keep]
        return self._loop(c, job_id, todo, work)

    def _rows(self, c, sql: str, *args) -> list[dict]:
        return [dict(r) for r in c.execute(sql, args)]

    def _run_identify(self, c, job_id, job, params) -> bool:
        """Pesquisa online. Nunca mexe no que o usuário editou; só preenche o que falta e avisa as diferenças."""
        scope = params.get("scope") or ("issues" if params.get("only_issues", True) else "missing")
        # retomando: não repete o que esta mesma tarefa já pesquisou
        rows = self._rows(c, "SELECT p.*, f.duration, f.path FROM proposals p JOIN files f ON f.id=p.file_id "
                             f"WHERE f.job_id=? AND {SEARCHABLE} AND {SCOPES[scope]} "
                             + (f"AND p.file_id IN ({','.join(str(int(i)) for i in params.get('ids') or [0])}) "
                                if scope == "ids" else "") +
                             "AND NOT (COALESCE(p.online_job,0)=? AND p.online_status!='failed')",
                          params["scan_job"], job_id)
        fast = params.get("fast", False)
        n = {"found": 0, "notfound": 0, "failed": 0, "diff": 0, "unsure": 0}
        streak, offline = [0], [False]
        failed_rows: list[dict] = []
        if rows and not online.reachable():
            self._set(c, job_id, total=len(rows), done=0)
            raise online.SearchError("sem conexão com a internet. Verifique e clique em “Retomar de onde parou”.")
        total = len(rows)
        # 1) com o ID do MusicBrainz nas tags (gravado pelo Picard): 1 pedido por álbum, sem pesquisar pelo nome
        by_id = self._identify_by_mbid(c, job_id, rows, fast)
        if by_id is None:
            return False
        n["found"] += len(by_id)
        n["diff"] += sum(by_id.values())
        # 2) sem artista e com título genérico: a pesquisa pelo nome só acharia música errada
        generic = {r["file_id"] for r in rows if r["file_id"] not in by_id and not r.get("artist")
                   and GENERIC_TITLE.match((r.get("title") or "").strip())}
        rows = [r for r in rows if r["file_id"] not in by_id and r["file_id"] not in generic]

        def fetch(r):
            r["_song"] = lambda: self._song(r)
            try:
                return online.find_match(r, r["duration"], fast), None
            except online.SoundMismatch as e:
                return e, None
            except Exception as e:
                return None, f"{type(e).__name__}: {e}"

        def save(r, out):
            res, err = out
            unsure = isinstance(res, online.SoundMismatch)
            status = "failed" if err else "unsure" if unsure else "found" if res else "notfound"
            n[status] += 1
            if err:
                failed_rows.append(r)
            scan = params["scan_job"]
            try:  # o painel ao vivo nunca pode impedir de gravar o resultado
                if r.get("_sound_d") is not None:
                    pct = max(0, round(100 * (1 - r["_sound_d"] / 0.5)))
                    LIVE.step(scan, r["file_id"], "sound", "bad" if unsure else "ok",
                              "som diferente" if unsure else f"som {pct}% compatível")
                elif unsure:
                    LIVE.step(scan, r["file_id"], "sound", "bad", "som não encontrado")
                LIVE.step(scan, r["file_id"], "online", "bad" if err or not res or unsure else "ok",
                          f"falhou: {_reason(err)}" if err else "não encontrada" if not res or unsure
                          else f"achada: {res[1].get('artist') or '?'} – {res[1].get('title') or '?'}")
            except Exception:
                pass
            if r.get("_new_sound"):
                c.execute("UPDATE files SET sound=? WHERE id=? AND sound IS NULL", (r["_new_sound"], r["file_id"]))
            if unsure:  # só avisa: o usuário decide
                iss = [i for i in json.loads(r["issues"] or "[]") if not i.startswith(("Som ", "Nome bate"))]
                iss.append(f"Nome bate, som não confirma: {res}")
                c.execute("UPDATE proposals SET issues=?, confidence=MIN(confidence,60) WHERE file_id=? AND edited=0",
                          (json.dumps(iss, ensure_ascii=False), r["file_id"]))
            elif res:
                if online.apply_details(c, r["file_id"], res[1], only_missing=True, source=res[0],
                                        agree=res[2], compare=True):
                    n["diff"] += 1
                if self._still_suspect(c, r["file_id"]):  # achada só pelo nome, e o som é o de outra música
                    n["found"] -= 1
                    n["unsure"] += 1
                    status = "unsure"
            c.execute("UPDATE proposals SET online_status=?, online_job=? WHERE file_id=? AND edited=0",
                      (status, job_id, r["file_id"]))
            streak[0] = streak[0] + 1 if err else 0
            if err:
                _log(f"tarefa {job_id}: {_short(r)}: {err}")
                if streak[0] >= OFFLINE_AFTER and not offline[0] and not online.reachable():
                    offline[0] = True
                    self._cancel[job_id].set()
                return "error"

        # 4 ao mesmo tempo: os limites de cada fonte (Deezer 8/s, iTunes 20/min, MusicBrainz 1/s) são
        # respeitados por online.Rate, valendo para todas as threads juntas
        live = {"stage": "online", "scan": params["scan_job"]}
        ok = self._ploop(c, job_id, rows, fetch, save, 4, **live)
        if ok and failed_rows and not offline[0]:
            # as que falharam ganham mais uma chance (um 503 passageiro some em minutos); os números
            # passam a refletir só o resultado final: quem falhou e depois achou conta como achada
            again = list(failed_rows)
            failed_rows.clear()
            n["failed"] = 0
            streak[0] = 0
            ok = self._ploop(c, job_id, again, fetch, save, 4, **live)
        if offline[0]:
            raise online.SearchError("a internet caiu no meio da pesquisa. Clique em “Retomar de onde parou”.")
        if ok:
            msg = f"{n['found']} de {total - len(generic)} músicas encontradas online · {n['notfound']} não encontradas"
            if by_id:
                msg += f" · {len(by_id)} pelo ID do MusicBrainz"
            if generic:
                msg += f" · {len(generic)} sem nome (ficam para o reconhecimento pelo som)"
            if n["unsure"]:
                msg += f" · {n['unsure']} com nome igual, mas som diferente (filtro “Som não confirma”)"
            if n["failed"]:
                msg += f" · {n['failed']} não puderam ser pesquisadas"
            if n["diff"]:
                msg += f" · {n['diff']} com diferenças (filtro “Diferenças” na Revisão)"
            if not total:
                msg = "Nenhuma música para pesquisar nesta opção. Para refazer, escolha “Todas de novo”."
            self._set(c, job_id, message=msg)
        return ok

    @staticmethod
    def _still_suspect(c, file_id: int) -> bool:
        """Continua com o aviso de mesmo som (a prévia não confirmou)? Então a confiança não sobe."""
        row = c.execute("SELECT issues FROM proposals WHERE file_id=? AND edited=0", (file_id,)).fetchone()
        if not row or not any(i.startswith(crosscheck.NOTE) for i in json.loads(row["issues"] or "[]")):
            return False
        c.execute("UPDATE proposals SET confidence=MIN(confidence,60) WHERE file_id=?", (file_id,))
        return True

    @staticmethod
    def _mbid_differences(r: dict, d: dict) -> list[str]:
        """O que o MusicBrainz (pelo ID) diz de diferente no título, artista e faixa (o arquivo fica
        como está; só avisa, para o usuário decidir)."""
        out = []
        if r.get("title") and d.get("title") and \
                analyze.key(online._song_name(r["title"])) != analyze.key(online._song_name(d["title"])):
            out.append(f"Online diz: título “{d['title']}” (pelo ID do MusicBrainz)")
        if r.get("artist") and d.get("artist") and not online._artist_in(r["artist"], d["artist"]):
            out.append(f"Online diz: artista “{d['artist']}” (pelo ID do MusicBrainz)")
        ta, tb = str(r.get("tracknumber") or ""), str(d.get("tracknumber") or "")
        if ta.isdigit() and tb.isdigit() and int(ta) != int(tb):
            out.append(f"Online diz: faixa {tb} (pelo ID do MusicBrainz)")
        return out

    def _identify_by_mbid(self, c, job_id: int, rows: list[dict], fast: bool) -> dict[int, bool] | None:
        """As músicas com o ID do MusicBrainz nas tags (como o Picard): o lançamento inteiro num pedido só.
        Só completa o que falta; o ID manda, então vale 100 (90 se título, artista ou faixa do arquivo
        forem outros: aparece em “Diferenças”). Devolve file_id → teve diferença (None = cancelaram)."""
        # o ID pode ser de outra gravação: com o som igual ao de outra música, quem decide é a prévia oficial
        use = [r for r in rows if (r.get("mb_release") or r.get("mb_recording"))
               and not any(i.startswith(crosscheck.NOTE) for i in json.loads(r.get("issues") or "[]"))]
        if not use:
            return {}
        self._set(c, job_id, total=len(use), done=0, message="Consultando o MusicBrainz pelo ID gravado nas músicas...")

        def step(k, total):  # progresso; espera se pausada; False = cancelaram
            self._set(c, job_id, done=k, total=total)
            while self._gate(job_id) == "wait":
                self._cancel[job_id].wait(0.2)
            return self._gate(job_id) != "stop"
        hits = mb.by_mbid(use, step)
        if not self._wait_gate(c, job_id):
            return None
        diffs: dict[int, bool] = {}
        for r in use:
            d = hits.get(r["file_id"])
            if not d:
                continue
            diff = self._mbid_differences(r, d)
            diffs[r["file_id"]] = bool(diff)
            if r.get("album"):  # o mesmo lançamento, talvez com outra grafia: o álbum do arquivo fica
                d = {k: v for k, v in d.items() if k != "album"}
            online.apply_details(c, r["file_id"], d, only_missing=True, source="musicbrainz")
            row = c.execute("SELECT issues FROM proposals WHERE file_id=?", (r["file_id"],)).fetchone()
            iss = [i for i in json.loads(row["issues"] or "[]") if not i.startswith(("Confirmado", "Online diz"))]
            iss += ["Confirmado pelo ID do MusicBrainz"] + diff
            c.execute("UPDATE proposals SET issues=?, confidence=?, online_status='found', online_job=? "
                      "WHERE file_id=? AND edited=0",
                      (json.dumps(iss, ensure_ascii=False), 90 if diff else 100, job_id, r["file_id"]))
        c.commit()
        if not fast and hits:  # o MusicBrainz não traz capa nem gênero: a pesquisa rápida completa só isso
            need = []
            for fid in hits:
                need += self._rows(c, "SELECT p.*, f.duration, f.path FROM proposals p JOIN files f ON f.id=p.file_id "
                                      "WHERE p.file_id=? AND p.edited=0 AND (p.cover IS NULL OR p.genre IS NULL)", fid)

            def fetch(r):
                try:
                    return online.find_match(r, r["duration"], True)
                except Exception:  # capa e gênero são extras: falha não muda o achado
                    return None

            def save(r, res):
                if not res:
                    return
                d = res[1]
                cover = d.get("cover") if online.same_album(d.get("album"), r.get("album")) else None
                c.execute("UPDATE proposals SET genre=COALESCE(genre,?), cover=COALESCE(cover,?) "
                          "WHERE file_id=? AND edited=0", (d.get("genre"), cover, r["file_id"]))
            if need and not self._ploop(c, job_id, need, fetch, save, 4, stage="online",
                                              scan=json.loads(self.get(job_id)["params"])["scan_job"]):
                return None
        return diffs

    def _run_confirm(self, c, job_id, job, params) -> bool:
        rows = self._rows(c, "SELECT p.*, f.duration FROM proposals p JOIN files f ON f.id=p.file_id "
                             "WHERE f.job_id=? AND p.edited=0 AND p.source!='local' AND p.confidence < 100 "
                             "AND COALESCE(p.online_status,'')!='unsure' "
                             "AND f.error IS NULL", params["scan_job"])
        ok_n = [0]

        def save(r, src):
            LIVE.step(params["scan_job"], r["file_id"], "online", "ok" if src else "bad",
                      f"confirmada em {src}" if src else "sem confirmação")
            if src:
                online.apply_details(c, r["file_id"], {}, only_missing=True, source=r["source"], agree=[src])
                ok_n[0] += 1

        ok = self._ploop(c, job_id, rows, lambda r: online.find_confirmation(r, r["duration"]), save, 3,
                        stage="online", scan=params["scan_job"])
        if ok:
            self._set(c, job_id, message=f"{ok_n[0]} de {len(rows)} músicas confirmadas em uma segunda fonte")
        return ok

    def _run_albums(self, c, job_id, job, params) -> bool:
        """Identifica o álbum inteiro (lista oficial de faixas) e anota as faixas que faltam."""
        groups = albums.groups(c, params["scan_job"])
        updated = [0]
        found = [0]

        def save(item, res):
            akey, local = item
            LIVE.step(params["scan_job"], akey, "online", "ok" if res else "bad",
                      "álbum identificado" if res else "álbum não encontrado")
            n = albums.apply(c, params["scan_job"], akey, local, res)
            updated[0] += n
            found[0] += 1 if res else 0

        ok = self._ploop(c, job_id, list(groups.items()), lambda it: albums.find_album(it[1]), save, 4,
                        stage="online", scan=params["scan_job"],
                        keyname=lambda it: (it[0], f"{it[1][0].get('album')} ({len(it[1])} faixas)"))
        if ok:
            self._set(c, job_id, message=f"{found[0]} de {len(groups)} álbuns identificados · "
                                         f"{updated[0]} músicas atualizadas. Veja as faixas que faltam em Álbuns.")
        return ok

    def _run_quality(self, c, job_id, job, params) -> bool:
        """Checa a qualidade do áudio (usa CPU: roda em paralelo, sem passar de ~90% do computador)."""
        rows = self._rows(c, "SELECT id, path, ext, bitrate, samplerate, bits, channels FROM files "
                             "WHERE job_id=? AND error IS NULL" + ("" if params.get("all") else " AND quality IS NULL"),
                          params["scan_job"])
        bad = [0]

        def fetch(r):
            return quality.check(Path(r["path"]), r["ext"], {k: r[k] for k in ("bitrate", "samplerate", "bits", "channels")})

        def save(r, res):
            iss, cut, info = res
            c.execute("UPDATE files SET quality=?, cutoff=?, bitrate=?, samplerate=?, bits=?, channels=? WHERE id=?",
                      (json.dumps(iss, ensure_ascii=False), cut, info.get("bitrate"), info.get("samplerate"),
                       info.get("bits"), info.get("channels"), r["id"]))
            bad[0] += 1 if iss else 0
            LIVE.step(params["scan_job"], r["id"], "quality", "bad" if iss else "ok",
                      str(iss[0]) if iss else "qualidade boa")

        remote = bool(rows) and organize.is_remote(Path(rows[0]["path"]))
        ok = self._ploop(c, job_id, rows, fetch, save, perf.workers(remote, "cpu"),
                         stage="quality", scan=params["scan_job"])
        if ok:
            self._set(c, job_id, message=f"{bad[0]} de {len(rows)} músicas com algum alerta de qualidade "
                                         "(filtro “Qualidade” na Revisão).")
        return ok

    def _run_fingerprint(self, c, job_id, job, params) -> bool:
        """Reconhece pelo som (AcoustID) as músicas que não foram achadas pelas tags."""
        sql = ("SELECT p.*, f.path, f.duration, f.sound, f.size, f.mtime FROM proposals p "
               "JOIN files f ON f.id=p.file_id WHERE f.job_id=? AND f.error IS NULL AND p.edited=0")
        if not params.get("all"):
            sql += f" AND (p.source='local' OR p.issues LIKE '%\"{crosscheck.NOTE}:%')"
        rows = self._rows(c, sql, params["scan_job"])
        found = [0]

        # 1) impressões digitais em paralelo; 2) AcoustID em lotes de 10; 3) MusicBrainz escolhe o álbum
        fps: dict[int, tuple[float, str]] = {}

        def fetch(r):  # uma leitura só: se o som já está guardado nem decodifica de novo
            if r["sound"] and r["duration"]:  # sem duração o AcoustID não acha: lê o áudio (dá a duração real)
                return fingerprint.from_raw(r["sound"], r["duration"]) + (None,)
            return fingerprint.compute_all(Path(r["path"]))

        def keep(r, res):  # grava na thread da tarefa; o som só vale se o arquivo não mudou
            fps[r["file_id"]] = res[:2]
            if res[2] is not None:
                try:
                    st = Path(r["path"]).stat()
                except OSError:
                    return
                if (st.st_size, st.st_mtime) == (r["size"], r["mtime"]):
                    c.execute("UPDATE files SET sound=? WHERE id=? AND (sound IS NULL OR length(sound)=0)",
                              (res[2], r["file_id"]))
        if not self._ploop(c, job_id, rows, fetch, keep, perf.workers(False, "cpu"),
                           stage="audio", scan=params["scan_job"]):
            return False
        todo = [r for r in rows if r["file_id"] in fps]
        hits: dict[int, dict] = {}
        self._set(c, job_id, total=len(todo), done=0, message="Consultando o AcoustID...")
        for start in range(0, len(todo), fingerprint.BATCH):
            if not self._wait_gate(c, job_id):
                return False
            chunk = todo[start:start + fingerprint.BATCH]
            for r, hit in zip(chunk, fingerprint.lookup_many([fps[r["file_id"]] for r in chunk])):
                if hit:
                    hits[r["file_id"]] = {**hit, "_folder": str(Path(r["path"]).parent)}
            self._set(c, job_id, done=start + len(chunk))
        if not self._wait_gate(c, job_id):
            return False
        self._set(c, job_id, done=0, message="Consultando o MusicBrainz...")

        def step(n, total):  # progresso; espera se pausada; False = cancelaram
            self._set(c, job_id, done=n, total=total)
            while self._gate(job_id) == "wait":
                self._cancel[job_id].wait(0.2)
            return self._gate(job_id) != "stop"
        mb_details = self._mb_details(rows, hits, step)
        if not self._wait_gate(c, job_id):
            return False

        def save(r, hit):
            if not hit:
                return
            found[0] += 1
            no_tags = any(i.startswith(("Sem título", "Sem artista")) for i in json.loads(r["issues"]))
            if online._same(hit, r) or r["source"] == "local" and no_tags:
                d = {**online.detail_of(hit), **mb_details.get(r["file_id"], {})}
                if r["source"] != "local":  # já achada por outra fonte: o som confirma
                    online.apply_details(c, r["file_id"], {}, only_missing=True, source=r["source"], agree=["acoustid"])
                else:  # sem tags: o som manda no título/artista
                    online.apply_details(c, r["file_id"], d, only_missing=not no_tags, source="acoustid")
                iss = json.loads(c.execute("SELECT issues FROM proposals WHERE file_id=?", (r["file_id"],)).fetchone()[0])
                if any(i.startswith(crosscheck.NOTE) for i in iss):  # o som é mesmo desta: o nome errado é o da outra
                    c.execute("UPDATE proposals SET issues=?, online_status=CASE WHEN online_status='unsure' THEN 'found' "
                              "ELSE online_status END WHERE file_id=?",
                              (json.dumps([i for i in iss if not i.startswith((crosscheck.NOTE, "Nome bate"))],
                                          ensure_ascii=False), r["file_id"]))
            elif r["source"] == "local" and r.get("online_status") in ("notfound", None) \
                    and online.same_title_by_sound(r.get("title"), hit) and by_sound_name(r, hit):
                pass  # o artista da tag era o canal/selo: achada de novo com o nome que o som deu
            else:
                note = f"Pelo som (AcoustID) parece: {hit['artist']} – {hit['title']}"
                old = json.loads(r["issues"])
                issues = list(dict.fromkeys(old + [note]))  # sem repetir (as versões antigas repetiam a cada rodada)
                if issues != old:
                    c.execute("UPDATE proposals SET issues=? WHERE file_id=?",
                              (json.dumps(issues, ensure_ascii=False), r["file_id"]))

        def by_sound_name(r, hit) -> bool:
            """Rip do YouTube: o título bate com o som, o artista é o canal. Pesquisa com o nome que o som
            deu; vale só o que a pesquisa achar (as regras de certeza são as de sempre)."""
            prop = {**r, "artist": hit["artist"], "title": hit["title"], "album": None, "albumartist": None}
            prop["_song"] = lambda: self._song(r)
            try:
                res = online.find_match(prop, r["duration"], False)
            except Exception:
                return False
            if not res:
                return False
            d = {"artist": hit["artist"], "title": hit["title"], **res[1]}
            online.apply_details(c, r["file_id"], d, only_missing=False, source=res[0], agree=[*res[2], "acoustid"])
            iss = [i for i in json.loads(c.execute("SELECT issues FROM proposals WHERE file_id=?",
                                                   (r["file_id"],)).fetchone()[0]) if not i.startswith("Pelo som")]
            c.execute("UPDATE proposals SET issues=?, online_status='found', online_job=? WHERE file_id=?",
                      (json.dumps(iss, ensure_ascii=False), job_id, r["file_id"]))
            return True

        errors = (self.get(job_id) or {}).get("errors") or 0
        self._set(c, job_id, total=len(rows), done=0, message=None)
        for n, r in enumerate(rows, 1):
            hit = hits.get(r["file_id"])
            LIVE.step(params["scan_job"], r["file_id"], "sound", "ok" if hit else "bad",
                      f"som reconhecido: {hit['artist']} – {hit['title']}" if hit else "som não encontrado")
            try:
                save(r, hit)
            except Exception as e:  # uma música problemática não pode parar a tarefa
                errors += 1
                _log(f"tarefa {job_id}: {_short(r)}: {type(e).__name__}: {e}")
            if n % 50 == 0:
                self._set(c, job_id, done=n, errors=errors)
        self._set(c, job_id, done=len(rows), errors=errors,
                  message=f"{found[0]} de {len(rows)} músicas reconhecidas pelo som")
        return True

    def _wait_gate(self, c, job_id: int) -> bool:
        """Espera enquanto pausada; False (e marca cancelada) se cancelaram."""
        while self._gate(job_id) == "wait":
            self._cancel[job_id].wait(0.2)
        if self._gate(job_id) == "stop":
            self._set(c, job_id, status="cancelled")
            return False
        return True

    @staticmethod
    def _mb_details(rows: list, hits: dict[int, dict], step=lambda n, total: True) -> dict[int, dict]:
        """file_id → tags do lançamento escolhido no MusicBrainz (álbum de estúdio original, o mesmo
        para a pasta). Só para as sem fonte cujo som vai valer (as outras não usam os dados).
        Se o MusicBrainz falhar, {}: ficam só os dados do AcoustID. step(n, total) → False para parar."""
        def no_tags(r):
            return any(i.startswith(("Sem título", "Sem artista")) for i in json.loads(r["issues"]))
        use = [r for r in rows if r["file_id"] in hits and r["source"] == "local"
               and (no_tags(r) or online._same(hits[r["file_id"]], r))]
        step(0, len(use))
        try:
            recs = mb.recordings([hits[r["file_id"]].get("id") for r in use])
            prefer = mb.harmonize(hits)
            out = {}
            for n, r in enumerate(use):
                if not step(n, len(use)):
                    break
                rec = recs.get(hits[r["file_id"]].get("id"))
                if not rec:
                    continue
                chosen = mb.pick_release(rec, prefer_album=None if no_tags(r) else r["album"],
                                         prefer_rg=prefer.get(r["file_id"]))
                if not chosen:
                    continue
                # sem consultar o lançamento (1 a 7 s por pedido): a busca já diz faixa, disco e data;
                # gravadora e código de barras ficam para o “Completar” (Deezer)
                out[r["file_id"]] = {k: v for k, v in mb.details(rec, chosen).items() if v}
            else:
                step(len(use), len(use))
            return out
        except Exception as e:
            _log(f"MusicBrainz falhou no reconhecimento pelo som: {type(e).__name__}: {e}")
            return {}

    def _run_lyrics(self, c, job_id, job, params) -> bool:
        """Baixa letras (LRCLIB) das músicas que não têm .lrc/.txt na pasta. O arquivo .lrc é criado
        ao organizar (com “Levar letras”), junto da música."""
        rows = self._rows(c, "SELECT p.*, f.path, f.duration FROM proposals p JOIN files f ON f.id=p.file_id "
                             "WHERE f.job_id=? AND f.error IS NULL AND p.dup_of IS NULL AND p.title IS NOT NULL",
                          params["scan_job"])
        had = sum(1 for r in rows if r["lyrics"])
        known_missing = [r for r in rows if not r["lyrics"] and r["lyrics_status"] and params.get("auto")]
        rows = [r for r in rows if not r["lyrics"] and not (r["lyrics_status"] and params.get("auto"))]
        cache = organize.DirCache()
        self._set(c, job_id, message="Verificando quais músicas já têm letra...")
        todo = []
        for r in rows:
            src = Path(r["path"])
            names = cache.files(src.parent)
            if not any(names.get(os.path.normcase(src.stem + e)) for e in organize.LYRIC_EXTS):
                todo.append(r)
            else:
                had += 1
        found = [0]

        def save(r, text):
            c.execute("UPDATE proposals SET lyrics=?, lyrics_status=? WHERE file_id=? AND lyrics IS NULL "
                      "AND title IS ? AND artist IS ?",  # não grava se você mudou a música enquanto isso
                      (text, None if text else "notfound", r["file_id"], r["title"], r["artist"]))
            found[0] += 1 if text else 0
            LIVE.step(params["scan_job"], r["file_id"], "lyrics", "ok" if text else "bad",
                      "letra achada" if text else "sem letra")

        ok = self._ploop(c, job_id, todo, lambda r: online.find_lyrics(r, r["duration"]), save, 4,
                         stage="lyrics", scan=params["scan_job"])
        if ok:
            bad = (self.get(job_id) or {}).get("errors") or 0
            none = len(todo) - found[0] - bad + len(known_missing)
            where = "no LRCLIB nem no Vagalume" if online.KEYS.get("vagalume_key") else "no LRCLIB"
            self._set(c, job_id, message=f"Letras: {found[0]} {'nova' if found[0] == 1 else 'novas'} · {had} já tinham · "
                                         f"{none} não existem {where}"
                                         + (f" · {bad} não puderam ser pesquisadas" if bad else "")
                                         + ". O .lrc é criado ao organizar (com “Levar letras”).")
        return ok

    def _run_covers(self, c, job_id, job, params) -> bool:
        """Procura capas para as músicas sem capa (no arquivo e na proposta), uma busca por álbum."""
        rows = [dict(r) for r in c.execute(
            """SELECT f.id, f.path, p.artist, p.albumartist, p.album, p.title FROM files f
               JOIN proposals p ON p.file_id=f.id
               WHERE f.job_id=? AND f.error IS NULL AND p.dup_of IS NULL AND p.cover IS NULL""",
            (params["scan_job"],))]
        self._set(c, job_id, message="Verificando quais músicas já têm capa...")
        groups: dict[tuple, list[dict]] = {}
        dir_albums: dict[str, set] = {}  # a imagem da pasta só serve se a pasta é de um álbum só
        for x in c.execute("SELECT f.path, p.album FROM files f JOIN proposals p ON p.file_id=f.id "
                           "WHERE f.job_id=? AND f.error IS NULL", (params["scan_job"],)):
            dir_albums.setdefault(str(Path(x["path"]).parent), set()).add(analyze.key(x["album"] or ""))
        dirs = organize.DirCache()
        remote = bool(rows) and organize.is_remote(Path(rows[0]["path"]))
        have = {r["id"]: h for r, h, _ in perf.pmap(rows, lambda r: covers.has_embedded(Path(r["path"])),
                                                    perf.workers(remote), lambda: self._gate(job_id))}
        for r in rows:
            if have.get(r["id"]):
                continue
            aa = r["albumartist"] or r["artist"]
            k = (analyze.key(aa or ""), analyze.key(r["album"] or "")) if r["album"] else ("", str(r["id"]))
            groups.setdefault(k, []).append(r)
        found = [0]
        total = sum(len(g) for g in groups.values())

        def work(g):
            try:
                return work_(g)
            finally:  # cancelada ou com erro no meio: não deixa a música "rodando" no painel
                for x in g:
                    LIVE.finish(params["scan_job"], x["id"])

        def work_(g):
            r = g[0]
            for x in g:
                LIVE.begin(params["scan_job"], x["id"], Path(x["path"]).name, "cover")
            url = covers.find_cover(r["albumartist"] or r["artist"], r["album"],
                                    None if r["album"] and len(g) > 1 else r["title"])  # capa de uma faixa não é a do álbum
            time.sleep(0.3)  # respeita o limite das fontes
            got = []
            for x in g:
                u, d = url, str(Path(x["path"]).parent)
                if not u and len(dir_albums.get(d, ())) == 1:
                    img = covers.folder_image(Path(d), dirs.files(d).values())
                    u = f"file:{img}" if img else None
                if u:
                    got.append((u, x["id"]))
            if got:
                with c:
                    c.executemany("UPDATE proposals SET cover=? WHERE file_id=? AND cover IS NULL", got)
            found[0] += len(got)
            have_c = {i for _u, i in got}
            for x in g:
                LIVE.step(params["scan_job"], x["id"], "cover", "ok" if x["id"] in have_c else "bad",
                          "capa encontrada" if x["id"] in have_c else "sem capa")
            return "ok"
        self._set(c, job_id, message=None)
        ok = self._loop(c, job_id, list(groups.values()), work)
        if ok:
            self._set(c, job_id, message=f"Capa encontrada para {found[0]} de {total} músicas sem capa. "
                                         "Ela é gravada nos arquivos ao organizar (com “Corrigir as tags”).")
        return ok

    def pause(self, job_id: int) -> None:
        if job_id in self._pause:
            self._pause[job_id].set()
            if job_id in self._timers:
                self._timers[job_id].pause()
            c = self._conn(); self._set(c, job_id, status="paused"); c.close()

    def resume(self, job_id: int) -> None:
        if job_id in self._pause and self._threads[job_id].is_alive():
            self._pause[job_id].clear()
            self._timers[job_id].resume()
            c = self._conn(); self._set(c, job_id, status="running"); c.close()

    def cancel(self, job_id: int) -> None:
        if job_id in self._cancel:
            self._cancel[job_id].set()

    ACTIVE = ("queued", "running", "paused")

    def wait(self, job_id: int, timeout: float | None = None) -> dict:
        """Espera a tarefa terminar (ou o tempo acabar) e devolve como ela está. Espera também o que a
        própria tarefa faz logo depois de concluir (ex.: a análise inicia a leitura do som)."""
        end = None if timeout is None else time.monotonic() + timeout

        def left():
            return None if end is None else max(0.0, end - time.monotonic())
        t = self._threads.get(job_id)
        if t:
            t.join(left())
        while True:
            job = self.get(job_id) or {}
            if job.get("status") not in self.ACTIVE or (end is not None and time.monotonic() >= end):
                return job
            if t is not None and not t.is_alive():
                return job  # a thread acabou sem atualizar a tarefa: não espera para sempre
            time.sleep(0.2)

    def wait_scan_idle(self, scan_job: int, timeout: float | None = None) -> None:
        """Espera não haver tarefa em andamento sobre esta análise (som, capas, letras que rodam sozinhas)."""
        end = None if timeout is None else time.monotonic() + timeout
        while end is None or time.monotonic() < end:
            busy = [j["id"] for j in self.list_jobs(1000) if j["status"] in self.ACTIVE
                    and json.loads(j["params"] or "{}").get("scan_job") == scan_job
                    and not (j["id"] in self._threads and not self._threads[j["id"]].is_alive())]  # parada à toa
            if not busy:
                return
            self.wait(busy[0], None if end is None else min(1.0, max(0.0, end - time.monotonic())))

    def recover_interrupted(self) -> int:
        c = self._conn()
        try:
            fresh = []
            for j in c.execute("SELECT params FROM jobs WHERE kind='identify' "
                               "AND status IN ('running','paused','queued')").fetchall():
                try:
                    pr = json.loads(j["params"] or "{}")
                except ValueError:
                    continue
                if pr.get("scope") == "ids" and pr.get("ids"):
                    fresh.append(pr)
            with c:
                n = c.execute("UPDATE jobs SET status='interrupted', updated_at=? "
                              "WHERE status IN ('running','paused','queued')", (now(),)).rowcount
            for pr in fresh:  # "limpar e buscar de novo" cortada ao meio: nada fica em branco nem com fresh=1
                try:
                    self._fresh_done(c, pr, recognize=False)
                except Exception as e:
                    _log(f"recuperar busca do zero: {type(e).__name__}: {e}")
            return n
        finally:
            c.close()

    def retry_failed(self, job_id: int) -> None:
        """Refaz só o que falhou numa organização já terminada."""
        job = self.get(job_id)
        if not job or job["kind"] != "organize" or job["status"] != "completed":
            return
        c = self._conn()
        try:
            with c:
                c.execute("UPDATE operations SET status='pending', error=NULL "
                          "WHERE job_id=? AND status='error'", (job_id,))
        finally:
            c.close()
        self.resume_interrupted(job_id)

    def resume_interrupted(self, job_id: int) -> None:
        with self._lock:
            t = self._threads.get(job_id)
            if t and t.is_alive():
                return
            self._launch(job_id)
