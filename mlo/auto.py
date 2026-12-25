"""Organização automática (modo servidor): de tempos em tempos a pasta vigiada (ex.: _MOVER) é analisada e
pesquisada; só o que o Tagwise tem certeza vai para a biblioteca, o resto vai para <vigiada>/_Revisar para
revisar à mão no painel. Nada é apagado e as duas organizações dá para desfazer."""
import json
import os
import threading
import time
from pathlib import Path

from mlo import config, db, organize, scanner, settings
from mlo.jobs import JobRunner, _log
from mlo.scanner import now

MIN_AGE = 120             # segundos sem mudar: arquivo mais novo pode estar chegando ainda (cópia pela rede)
RUN_TIMEOUT = 6 * 3600    # uma rodada nunca espera mais que isso pelas tarefas
TICK = 30                 # de quanto em quanto tempo olha as Configurações
SAFE_CONFIDENCE = 90
TIMEOUT_MSG = "Tempo esgotado esperando as tarefas. A próxima rodada continua de onde parou."


class Stop(Exception):
    """A rodada parou por um motivo conhecido (a mensagem vai para o histórico como está)."""


# avisos que tiram a certeza: a internet diz outra coisa, o som não foi conferido ou não bate com o nome
DOUBT_NOTES = ("Mesmo som de", "Online diz", "Som não conferido", "Nome bate", "Pelo som")
# avisos de identificação positiva: o som bateu com a prévia, 2+ fontes concordam ou o ID do MusicBrainz
SURE_NOTES = ("Som confirmado", "Confirmado em ", "Confirmado pelo ID do MusicBrainz")


def _issues(row: dict) -> list[str]:
    v = row.get("issues")
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return []
    return [str(i) for i in v or []]


def _minor_diff(note: str) -> bool:
    """'Online diz: ano 2023, faixa 4' → só ano/faixa diferentes (álbum, título e artista não são menores)."""
    if not note.startswith("Online diz:"):
        return False
    items = [i.replace("(pelo ID do MusicBrainz)", "").strip()
             for i in note[len("Online diz:"):].split(",")]
    return bool(items) and all(i.startswith(("ano ", "faixa ")) for i in items)


def is_safe(row: dict) -> bool:
    """Dá para levar sozinha? Achada online com confiança alta, sem dúvida no som, sem diferença avisada e
    sem ser duplicata; e identificada de verdade: pelo som (AcoustID), pelo ID do MusicBrainz, com o som
    conferido na prévia ou com 2+ fontes concordando. Só o nome numa fonte vai para revisão.
    Ter sido editada à mão não muda nada."""
    if not ((row.get("confidence") or 0) >= SAFE_CONFIDENCE and row.get("online_status") != "unsure"
            and (row.get("source") or "local") != "local" and row.get("dup_of") is None):
        return False
    issues = _issues(row)
    if "Som confirmado" in issues or row.get("source") == "acoustid":
        issues = [i for i in issues if not _minor_diff(i)]  # o som já disse quem é: ano/faixa não pesam
    if any(i.startswith(DOUBT_NOTES) for i in issues):
        return False
    return row.get("source") == "acoustid" or any(i.startswith(SURE_NOTES) for i in issues)


def hold_root(s: dict, watch: Path) -> Path:
    """Onde ficam _Revisar e _Substituídas: a pasta escolhida, ou a própria pasta vigiada. Fora dela é mais
    seguro quando outro app cuida da vigiada (o Aurral apaga mp3/m4a da pasta dele ao trocar por qualidade)."""
    v = str(s.get("auto_hold") or "").strip().strip('"')
    return Path(v) if v else Path(watch)


def _changed_at(st: os.stat_result) -> float:
    """Última mudança. No Linux (NAS) a cópia pela rede mantém a data do original, mas a ctime é a da
    escrita: vale a mais nova. No Windows st_ctime é a criação (também serve)."""
    return max(st.st_mtime, st.st_ctime)


def stable_files(root: Path, min_age: float = MIN_AGE, skip=()) -> list[Path]:
    """Músicas da pasta (sem _Revisar/_Duplicadas) que não mudam há min_age segundos.
    Pasta que não existe (outro app apaga a _MOVER vazia) = nenhuma."""
    root = Path(root)
    if not root.is_dir():
        return []
    limit = time.time() - min_age
    out = []
    for p, _, _ in scanner.iter_audio_entries([root], skip):
        try:
            if _changed_at(p.stat()) <= limit:
                out.append(p)
        except OSError:
            continue
    return out


class AutoOrganizer:
    def __init__(self, runner: JobRunner, data_dir: Path):
        self.runner = runner
        self.data_dir = Path(data_dir)
        self.min_age = MIN_AGE
        self.timeout = RUN_TIMEOUT
        self._run_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_end: float | None = None  # time.time() do fim da última rodada

    # ---------- agenda ----------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="tagwise-auto")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(2)  # uma rodada em andamento não segura o fechamento (thread daemon)

    def running(self) -> bool:
        return self._run_lock.locked()

    def next_run(self) -> float | None:
        """Quando roda de novo (time.time()); None se desligada."""
        s = settings.load(self.data_dir)
        if not (s["auto_enabled"] and s["auto_watch"] and s["auto_dest"]):
            return None
        if self.last_end is None:
            return time.time()
        return self.last_end + max(1, int(s["auto_interval"] or 1)) * 60

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                due = self.next_run()
                if due is not None and time.time() >= due:
                    self.run_once()
            except Exception as e:  # a vigia nunca para por causa de uma rodada
                _log(f"organização automática: {type(e).__name__}: {e}")
            self._stop.wait(TICK)

    def _skip(self) -> list[Path]:
        """Descarte e lixeira configurados: não entram na rodada, mesmo dentro da pasta vigiada."""
        s = settings.load(self.data_dir)
        return [Path(s[k]) for k in ("discard_dir", "trash_dir") if str(s.get(k) or "").strip()]

    # ---------- uma rodada ----------
    def run_once(self) -> dict:
        if not self._run_lock.acquire(blocking=False):
            return {"busy": True, "message": "A organização automática já está rodando."}
        try:
            return self._run()
        finally:
            self.last_end = time.time()
            self._run_lock.release()

    def _record(self, run_id: int, **fields) -> None:
        c = db.connect(self.runner.db_path)
        try:
            with c:
                c.execute(f"UPDATE auto_runs SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?",
                          (*fields.values(), run_id))
        finally:
            c.close()

    def _run(self) -> dict:
        s = settings.load(self.data_dir)
        watch, dest = str(s["auto_watch"]).strip(), str(s["auto_dest"]).strip()
        if not watch or not dest:
            return {"found": 0}
        try:
            wp = Path(watch).resolve()
        except OSError:
            return {"found": 0}
        stable = self._drop_parked(stable_files(wp, self.min_age, self._skip()))
        if not stable:
            return {"found": 0}
        c = db.connect(self.runner.db_path)
        try:
            with c:
                run_id = c.execute("INSERT INTO auto_runs(started_at, found, moved, review) VALUES(?,?,0,0)",
                                   (now(), len(stable))).lastrowid
        finally:
            c.close()
        res = {"run": run_id, "found": len(stable), "moved": 0, "review": 0, "message": None}
        try:
            self._pipeline(run_id, wp, Path(dest), s, stable, res)
        except Stop as e:
            res["message"] = str(e)
            _log(f"organização automática: {e}")
        except Exception as e:
            res["message"] = f"Erro: {type(e).__name__}: {e}"
            _log(f"organização automática falhou: {type(e).__name__}: {e}")
        self._record(run_id, finished_at=now(), moved=res["moved"], review=res["review"], message=res["message"])
        return res

    def _pipeline(self, run_id: int, watch: Path, dest: Path, s: dict, stable: list[Path], res: dict) -> None:
        if not (config.allowed(watch) and config.allowed(dest)):
            raise Stop("Pasta vigiada ou biblioteca fora das pastas permitidas.")
        if organize.inside(dest, watch) or organize._same_name(dest) == organize._same_name(watch):
            raise Stop("A biblioteca não pode ficar dentro da pasta vigiada.")
        hold = hold_root(s, watch)
        if not config.allowed(hold):
            raise Stop("A pasta para revisar está fora das pastas permitidas.")
        if organize.inside(hold, dest) or organize._same_name(hold) == organize._same_name(dest):
            raise Stop("A pasta para revisar não pode ficar dentro da biblioteca.")
        r = self.runner
        deadline = time.monotonic() + self.timeout

        def left() -> float:
            t = deadline - time.monotonic()
            if t <= 0:
                raise Stop(TIMEOUT_MSG)
            return t

        def wait(job_id: int, required: bool = True) -> dict:
            job = r.wait(job_id, left())
            if job.get("status") in r.ACTIVE:
                left()
                raise Stop(TIMEOUT_MSG)
            if required and job.get("status") != "completed":
                raise Stop(f"A tarefa #{job_id} não terminou. Nada foi movido; a próxima rodada tenta de novo.")
            return job

        scan = r.start_scan([watch])
        res["scan_job"] = scan
        self._record(run_id, scan_job=scan)
        wait(scan)
        r.wait_scan_idle(scan, left())
        left()  # o tempo acabou esperando: para aqui (nada é organizado)
        ids = self._ids_of(scan, stable)  # só as que já estavam paradas: as que estão chegando ficam
        wait(r.start_identify(scan, only_issues=False, fast=False, scope="auto"))
        wait(r.start_simple("fingerprint", scan), required=False)  # sem o som as com dúvida vão para revisão
        r.wait_scan_idle(scan, left())  # capa e letra (rodam sozinhas depois da pesquisa)
        left()
        safe = self._safe_ids(scan, ids)
        moved: set[int] = set()
        if safe:
            org = r.start_organize(scan, str(dest), s["auto_pattern"], "move", True, True, images=True, lyrics=True,
                                   include_unsure=False, file_ids=safe,
                                   replace_dir=str(hold / scanner.special_name("replaced", hold)))
            res["organize_job"] = org
            self._record(run_id, organize_job=org)
            wait(org)
            moved = self._done(org)
            res["moved"] = len(moved)
        rest = ids - moved - self._held(scan, "skip") - self._gone(scan)
        # as com dúvida e as que não foram (já estavam na biblioteca, erro...); "Não organizar" e as
        # descartadas ficam onde estão; "Para revisar" vai para _Revisar como as com dúvida
        if rest:
            job = r.start_move_to(scan, rest, str(hold / scanner.special_name("review", hold)))
            if job:
                res["review_job"] = job
                self._record(run_id, review_job=job)
                wait(job)
                res["review"] = len(self._done(job))

    def _drop_parked(self, stable: list[Path]) -> list[Path]:
        """Tira as marcadas "Não organizar" ou já descartadas/apagadas: ficam onde estão e não podem
        fazer toda rodada procurar online de novo."""
        if not stable:
            return stable
        c = db.connect(self.runner.db_path)
        try:
            parked: dict[str, bool] = {}
            for r in c.execute("SELECT path, hold, gone FROM files ORDER BY id"):  # vale a linha mais nova
                parked[organize._same_name(r["path"])] = r["hold"] == "skip" or bool(r["gone"])
        finally:
            c.close()
        return [p for p in stable if not parked.get(organize._same_name(p))]

    def _ids_of(self, scan: int, stable: list[Path]) -> set[int]:
        want = {organize._same_name(p) for p in stable}
        c = db.connect(self.runner.db_path)
        try:
            return {r["id"] for r in c.execute("SELECT id, path FROM files WHERE job_id=?", (scan,))
                    if organize._same_name(r["path"]) in want}
        finally:
            c.close()

    def _safe_ids(self, scan: int, ids: set[int]) -> set[int]:
        c = db.connect(self.runner.db_path)
        try:
            return {r["file_id"] for r in c.execute(
                "SELECT p.* FROM files f JOIN proposals p ON p.file_id=f.id WHERE f.job_id=? AND f.error IS NULL "
                "AND COALESCE(f.hold,'')='' AND COALESCE(f.gone,'')=''",
                (scan,)) if r["file_id"] in ids and is_safe(dict(r))}
        finally:
            c.close()

    def _held(self, scan: int, hold: str) -> set[int]:
        c = db.connect(self.runner.db_path)
        try:
            return {r[0] for r in c.execute("SELECT id FROM files WHERE job_id=? AND hold=?", (scan, hold))}
        finally:
            c.close()

    def _gone(self, scan: int) -> set[int]:
        c = db.connect(self.runner.db_path)
        try:
            return {r[0] for r in c.execute("SELECT id FROM files WHERE job_id=? AND COALESCE(gone,'')!=''", (scan,))}
        finally:
            c.close()

    def _done(self, job_id: int) -> set[int]:
        c = db.connect(self.runner.db_path)
        try:
            return {r[0] for r in c.execute("SELECT file_id FROM operations WHERE job_id=? AND status='done' "
                                            "AND file_id IS NOT NULL", (job_id,))}
        finally:
            c.close()

    def runs(self, limit: int = 20) -> list[dict]:
        c = db.connect(self.runner.db_path)
        try:
            return [dict(r) for r in c.execute("SELECT * FROM auto_runs ORDER BY id DESC LIMIT ?", (limit,))]
        finally:
            c.close()
