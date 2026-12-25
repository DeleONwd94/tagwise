"""Varredura da biblioteca (modo servidor): uma vez por mês lê a biblioteca, organiza sozinha só as músicas novas
de que tem certeza e completa tags vazias das antigas. Mudar uma música antiga de lugar ou descartar fica numa
lista para o usuário aprovar. Cada etapa fica no banco: se o app reiniciar, continua de onde parou."""
import json
import os
import re
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from mlo import analyze, config, crosscheck, db, fingerprint, online, organize, settings
from mlo.auto import Stop, is_safe
from mlo.jobs import JobRunner, _log
from mlo.scanner import now

TICK = 30
SETTLE = 90        # segundos entre gravar as tags e mover: o servidor de música percebe a mudança e mantém as contagens
RETRY = 3600       # falhou (sem internet, NAS ocupado): tenta de novo depois disto
MAX_TRIES = 48
MAX_CRASHES = 3
SHOW = 300         # itens por lista na tela; aprovar vale só para o que apareceu
STEPS = ("reset", "scan", "sound", "identify", "recognize", "organize", "report")
STEP_PT = {"reset": "Preparando", "scan": "Lendo as tags", "sound": "Lendo o som e a qualidade",
           "identify": "Pesquisando online", "recognize": "Reconhecendo pelo som", "organize": "Organizando as novas",
           "report": "Montando o relatório"}
CRASHED = "O Tagwise fechou 3 vezes nesta etapa (talvez falte memória). A varredura foi parada."
KINDS = ("moves", "wrong", "dups")  # listas que dá para aprovar


class Cancelled(Exception):
    pass


def library(s: dict) -> str:
    return str(s.get("auto_dest") or s.get("default_dest") or "").strip()


def slot(when: datetime, day: int, hour: int) -> datetime:
    """O horário marcado mais recente até `when` (dia 1 a 28 do mês)."""
    t = when.replace(day=day, hour=hour, minute=0, second=0, microsecond=0)
    if t > when:
        t = (t.replace(day=1) - timedelta(days=1)).replace(day=day)
    return t


def next_slot(when: datetime, day: int, hour: int) -> datetime:
    t = slot(when, day, hour)
    return (t.replace(day=28) + timedelta(days=7)).replace(day=day)


def _empty(k: str, v) -> bool:
    return not v or k in ("title", "artist", "album", "albumartist") and analyze.is_unknown(v)


def missing(row: dict, orig: dict) -> dict:
    """Só o que o arquivo não tem e a proposta sabe."""
    return {k: row[k] for k in organize.FILL_KEYS if row.get(k) and _empty(k, orig.get(k))}


class LibraryCheck:
    def __init__(self, runner: JobRunner, data_dir: Path):
        self.runner, self.data_dir = runner, Path(data_dir)
        self.settle = SETTLE
        self._stop, self._cancel, self._wake = threading.Event(), threading.Event(), threading.Event()
        self._lock, self._apply_lock = threading.Lock(), threading.Lock()
        self._thread: threading.Thread | None = None
        self._retry_at = 0.0
        self.applying: str | None = None

    # ---------- agenda ----------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True, name="tagwise-check")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(2)

    def _q(self, sql: str, *args) -> list[dict]:
        c = db.connect(self.runner.db_path)
        try:
            with c:
                return [dict(r) for r in c.execute(sql, args)]
        finally:
            c.close()

    def pending(self) -> dict | None:
        """A que está em andamento (ou esperando para continuar)."""
        return next(iter(self._q("SELECT * FROM library_checks WHERE status='running' ORDER BY id DESC LIMIT 1")), None)

    def checks(self, limit: int = 12) -> list[dict]:
        return self._q("SELECT id,started_at,finished_at,mode,status,step,scan_job,message FROM library_checks "
                       "ORDER BY id DESC LIMIT ?", limit)

    def get(self, check_id: int) -> dict | None:
        r = next(iter(self._q("SELECT * FROM library_checks WHERE id=?", check_id)), None)
        if r:
            r["report"] = json.loads(r["report"] or "{}")
        return r

    def running(self) -> bool:
        return self._lock.locked()

    def next_run(self) -> datetime | None:
        s = settings.load(self.data_dir)
        if not (s["check_enabled"] and library(s)):
            return None
        day, hour = s["check_day"], s["check_hour"]
        last = self._q("SELECT started_at FROM library_checks ORDER BY id DESC LIMIT 1")
        if last:
            return next_slot(datetime.fromisoformat(last[0]["started_at"]).astimezone().replace(tzinfo=None), day, hour)
        since = datetime.fromtimestamp(s["check_since"] or time.time())  # a primeira não espera o mês virar
        t = since.replace(hour=hour, minute=0, second=0, microsecond=0)
        return t if t >= since else t + timedelta(days=1)

    def begin(self, mode: str) -> int | None:
        """Começa agora (a vigia pega em seguida). None se já tem uma em andamento."""
        if self.pending():
            return None
        self._q("INSERT INTO library_checks(started_at,mode,status,step) VALUES(?,?,'running','reset')",
                now(), "all" if mode == "all" else "new")
        self._retry_at = 0
        self._cancel.clear()
        self._wake.set()
        return self.pending()["id"]

    def cancel(self) -> None:
        self._cancel.set()
        if not self.running():
            self._q("UPDATE library_checks SET status='cancelled', finished_at=? WHERE status='running'", now())
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                due = self.next_run()
                if not self.pending() and due and datetime.now() >= due:
                    self.begin(settings.load(self.data_dir)["check_mode"])
                if self.pending() and time.time() >= self._retry_at:
                    self.run_pending()
            except Exception as e:  # a vigia nunca para
                _log(f"varredura da biblioteca: {type(e).__name__}: {e}")
            self._wake.wait(TICK)
            self._wake.clear()

    # ---------- a varredura ----------
    def _save(self, check: dict, **fields) -> None:
        check.update(fields)
        self._q(f"UPDATE library_checks SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?", *fields.values(), check["id"])

    def run_pending(self) -> dict | None:
        check = self.pending()
        if not check or not self._lock.acquire(blocking=False):
            return None
        try:
            for step in STEPS[STEPS.index(check["step"]):]:
                if check["step"] != step:
                    self._save(check, step=step, starts=0)
                if check["starts"] >= MAX_CRASHES:
                    self._save(check, status="failed", finished_at=now(), message=CRASHED)
                    return self.get(check["id"])
                self._save(check, starts=check["starts"] + 1)
                getattr(self, f"_{step}")(check)
            self._save(check, status="done", finished_at=now(), message=None)
        except Cancelled:
            self._save(check, starts=0)
            if not self._stop.is_set():  # o app fechando não cancela: continua na volta
                self._save(check, status="cancelled", finished_at=now(), message=None)
        except Exception as e:
            tries = check["tries"] + 1
            msg = str(e) if isinstance(e, Stop) else f"Erro: {type(e).__name__}: {e}"
            _log(f"varredura da biblioteca ({check['step']}): {type(e).__name__}: {e}")
            self._save(check, tries=tries, starts=0, message=msg, **({"status": "failed", "finished_at": now()}
                                                          if tries >= MAX_TRIES else {}))
            self._retry_at = time.time() + RETRY
        finally:
            self._cancel.clear()
            self._lock.release()
        return self.get(check["id"])

    def _alive(self) -> None:
        if self._cancel.is_set() or self._stop.is_set():
            raise Cancelled

    def _wait(self, job_id: int) -> str:
        while True:
            try:
                self._alive()
            except Cancelled:
                self.runner.cancel(job_id)
                self.runner.wait(job_id, 30)
                raise
            job = self.runner.wait(job_id, 1)
            t = self.runner._threads.get(job_id)
            if job.get("status") not in self.runner.ACTIVE or not (t and t.is_alive()):
                return job.get("status") or "failed"

    def _must(self, job_id: int) -> None:
        if (st := self._wait(job_id)) != "completed":
            job = self.runner.get(job_id) or {}
            if st == "cancelled":
                raise Cancelled
            raise Stop(job.get("message") or f"A tarefa #{job_id} não terminou.")

    def _root(self) -> Path:
        s = settings.load(self.data_dir)
        lib = library(s)
        if not lib:
            raise Stop("Escolha a pasta da biblioteca nas Configurações.")
        root = Path(lib)
        if not config.allowed(root):
            raise Stop("A biblioteca está fora das pastas permitidas.")
        if not root.is_dir():
            raise Stop("A pasta da biblioteca não está acessível.")
        return root.resolve()

    def _reset(self, check: dict) -> None:
        root = str(self._root())
        if check["mode"] != "all":
            return
        inside = "(SELECT id FROM files WHERE substr(path,1,?)=?)"
        pre = root.rstrip("\\/") + os.sep
        c = db.connect(self.runner.db_path)
        try:
            with c:  # tamanho vazio = o arquivo é lido de novo por inteiro; o que o usuário editou fica
                c.execute("UPDATE proposals SET source='local', cover=NULL, online_status=NULL, online_job=NULL, "
                          "album_fix=NULL, lyrics_status=NULL, issues='[]', confidence=0 "
                          f"WHERE edited=0 AND file_id IN {inside}", (len(pre), pre))
                c.execute("UPDATE files SET size=NULL WHERE substr(path,1,?)=?", (len(pre), pre))
        finally:
            c.close()
        from mlo import mb
        mb.forget()

    def _scan(self, check: dict) -> None:
        job = self.runner.start_scan([self._root()])
        self._save(check, scan_job=job)
        self._must(job)
        if not self._q("SELECT 1 FROM files WHERE job_id=? LIMIT 1", job):
            raise Stop("Nenhuma música encontrada na pasta da biblioteca.")

    def _still_mine(self, scan: int) -> None:
        if not self._q("SELECT 1 FROM files WHERE job_id=? LIMIT 1", scan):
            raise Stop("Outra análise da biblioteca foi feita depois desta. Comece a varredura de novo.")

    def _sound(self, check: dict) -> None:
        scan = check["scan_job"]
        self._still_mine(scan)
        last = None
        while fingerprint.fpcalc_path():
            left = self._q("SELECT COUNT(*) n FROM files WHERE job_id=? AND error IS NULL AND "
                           "(sound IS NULL OR quality IS NULL)", scan)[0]["n"]
            if not left or left == last:  # sem avanço: arquivos que não dá para abrir agora
                break
            last = left
            job = next((j["id"] for j in self.runner.list_jobs(50) if j["kind"] == "sound" and j["status"] in
                        self.runner.ACTIVE and json.loads(j["params"] or "{}").get("scan_job") == scan), None)
            # pode ser interrompida pela organização automática (mover): começa de novo só com o que falta
            self._wait(job or self.runner.start_simple("sound", scan))
        self._alive()
        c = db.connect(self.runner.db_path)
        try:
            self.runner._crosscheck(c, scan)
        finally:
            c.close()

    def _identify(self, check: dict) -> None:
        self._still_mine(check["scan_job"])
        self._must(self.runner.start_identify(check["scan_job"], fast=True, scope="check"))

    def _recognize(self, check: dict) -> None:
        if online.KEYS.get("acoustid_key") and fingerprint.fpcalc_path():
            self._must(self.runner.start_simple("fingerprint", check["scan_job"]))

    def _rows(self, scan: int) -> list[dict]:
        rows = self._q("SELECT p.*, f.id, f.path, f.error, f.hold, f.gone, f.checked, f.quality, f.duration, f.size "
                       "FROM files f JOIN proposals p ON p.file_id=f.id WHERE f.job_id=? ORDER BY f.path", scan)
        kept = defaultdict(set)
        for k in self._q("SELECT path, kind FROM check_kept"):
            kept[k["path"]].add(k["kind"])
        for r in rows:
            r["kept"] = kept.get(r["path"], ())
        return rows

    def _organize(self, check: dict) -> None:
        scan, root = check["scan_job"], self._root()
        self._still_mine(scan)
        first = not self._q("SELECT 1 FROM library_checks WHERE status='done' LIMIT 1")
        rows = [r for r in self._rows(scan) if not r["error"] and not r["hold"] and not r["gone"] and is_safe(r)]
        if not check["fill_job"]:
            orig = {r["file_id"]: r for r in self._q(
                "SELECT t.* FROM tags_original t JOIN files f ON f.id=t.file_id WHERE f.job_id=?", scan)}
            old = {r["id"] for r in rows if (first or r["checked"]) and "tags" not in r["kept"]
                   and missing(r, orig.get(r["id"]) or {})}
            if old:
                self._save(check, fill_job=self.runner.start_retag(scan, old, fill=True, check=check["id"]))
        self._finish(check["fill_job"])
        if not check["organize_job"]:
            new = set() if first else {r["id"] for r in rows if not r["checked"] and "moves" not in r["kept"]}
            if new:
                self._save(check, organize_job=self.runner.start_organize(
                    scan, str(root), self._pattern(), "move", True, True, images=True, lyrics=True, file_ids=new,
                    check=check["id"]))
        self._finish(check["organize_job"])

    def _finish(self, job_id: int | None) -> None:
        """Espera a tarefa; se o app reiniciou no meio, continua a mesma (sem repetir o que já foi feito)."""
        if not job_id:
            return
        if (self.runner.get(job_id) or {}).get("status") in ("interrupted", "failed"):
            self.runner.resume_interrupted(job_id)
        self._must(job_id)

    def _pattern(self) -> str:
        return settings.load(self.data_dir)["auto_pattern"]

    # ---------- relatório ----------
    def _count(self, job_id: int | None) -> int:
        return self._q("SELECT COUNT(*) n FROM operations WHERE job_id=? AND status='done' AND file_id IS NOT NULL "
                       "AND src NOT LIKE ? AND COALESCE(error,'') NOT LIKE 'tags não gravadas%'", job_id, organize.LRCLIB + "%")[0]["n"] if job_id else 0

    def _report(self, check: dict) -> None:
        scan, root = check["scan_job"], self._root()
        self._still_mine(scan)
        first = not self._q("SELECT 1 FROM library_checks WHERE status='done' LIMIT 1")
        rows = self._rows(scan)
        by = {r["id"]: r for r in rows}

        def rel(p) -> str:
            try:
                return str(Path(p).relative_to(root))
            except ValueError:
                return str(p)

        def item(r, text="") -> dict:
            return {"id": r["id"], "path": rel(r["path"]), "text": text}
        live = [r for r in rows if not r["error"] and not r["gone"] and not r["hold"]]
        c = db.connect(self.runner.db_path)
        try:
            twins = self.runner.twins(c, scan)[1] if any(crosscheck.NOTE in (r["issues"] or "") for r in live) else {}
            certain = {r["id"] for r in live if is_safe(r) and "moves" not in r["kept"]}
            plan = organize.build_plan(c, scan, str(root), self._pattern(), True, mode="move", file_ids=certain)
        finally:
            c.close()
        moves = [item(by[p["file_id"]], rel(p["dst"])) for p in plan if p["file_id"] and p["status"] in ("ok", "warn")]
        wrong, doubt = [], []
        for r in live:
            iss = json.loads(r["issues"] or "[]")
            suspect = any(i.startswith(crosscheck.NOTE) for i in iss)
            right = next((o for o in twins.get(r["id"], ()) if confirmed(by.get(o["id"]) or o)), None) if suspect else None
            denied = [i for i in iss if i.startswith(("Nome bate", "Pelo som"))]
            if right and denied and not r["edited"]:
                if "wrong" not in r["kept"]:
                    wrong.append(item(r, f"{right.get('artist') or '?'} – {right.get('title') or '?'} · {rel(right['path'])}"))
            elif (suspect or r["online_status"] == "unsure") and not r["edited"]:
                doubt.append(item(r, " · ".join(i for i in iss if i.startswith(("Nome bate", "Pelo som", crosscheck.NOTE)))))
        gone = {w["id"] for w in wrong}
        dups = [item(r, rel(by[r["dup_of"]]["path"])) for r in live if r["dup_of"] in by and r["id"] not in gone
                and r["dup_of"] not in gone and "dups" not in r["kept"]]

        def quality(*words):
            return [item(r, q) for r in live for q in json.loads(r["quality"] or "[]") if any(w in q for w in words)]
        lists = {"moves": moves, "wrong": wrong, "dups": dups, "doubt": doubt,
                 "broken": [item(r, r["error"]) for r in rows if r["error"]] + quality("Erro ao decodificar"),
                 "fake": quality("convertido de", "alta resolução falsa"), "split": split_artists(rows, root)}
        self._save(check, report=json.dumps({
            "total": len(rows), "new": 0 if first else sum(not r["checked"] for r in rows), "first": first,
            "filled": self._count(check["fill_job"]), "organized": self._count(check["organize_job"]),
            "notfound": sum(r["online_status"] in ("notfound", "failed") for r in live),
            "lists": lists}, ensure_ascii=False))
        self._q("UPDATE files SET checked=? WHERE job_id=? AND checked IS NULL", check["id"], scan)

    # ---------- aprovar ----------
    def apply(self, check_id: int, kind: str, shown: list[int], keep: list[int]) -> str:
        """Faz o que foi aprovado (em segundo plano). keep = "deixar como está": não aparece mais."""
        check = self.get(check_id)
        if not check or kind not in KINDS or check["status"] != "done":
            return "bad"
        if self.running() or self.pending() or not self._apply_lock.acquire(blocking=False):
            return "busy"
        try:
            listed = {i["id"] for i in check["report"]["lists"][kind]}
            keep_ids = listed & set(keep)
            ids = (listed & set(shown)) - keep_ids
            live = {r["id"]: r["path"] for r in self._q("SELECT id, path FROM files WHERE job_id=?", check["scan_job"])}
            if ids and not ids & live.keys():
                return self._free("stale")
            dest = None
            if kind != "moves" and ids:
                dest = str(settings.load(self.data_dir).get("discard_dir") or "").strip()
                if not dest or not config.allowed(Path(dest)) or organize.inside(Path(dest), self._root()):
                    return self._free("nodiscard")
            for i in keep_ids & live.keys():
                self._q("INSERT OR IGNORE INTO check_kept(path,kind) VALUES(?,?)", live[i], kind)
            self.applying = kind
        except Exception:
            self._free("")
            raise
        threading.Thread(target=self._apply, args=(check, kind, ids & live.keys(), keep_ids, dest), daemon=True).start()
        return "started"

    def _free(self, res: str) -> str:
        self.applying = None
        self._apply_lock.release()
        return res

    def _apply(self, check: dict, kind: str, ids: set[int], keep: set[int], dest: str | None) -> None:
        scan, done = check["scan_job"], set()
        try:
            if ids and kind == "moves":
                self._wait(self.runner.start_retag(scan, ids, fill=False, check=check["id"]))
                self._stop.wait(self.settle)
                job = self.runner.start_organize(scan, str(self._root()), self._pattern(), "move", False, True,
                                                 images=True, lyrics=True, file_ids=ids, check=check["id"])
                self._wait(job)
            elif ids:
                job = self.runner.start_move_to(scan, ids, dest, gone="discard")
                if job:
                    self._wait(job)
            if ids and job:
                done = {r["file_id"] for r in self._q("SELECT file_id FROM operations WHERE job_id=? AND status='done' "
                                                      "AND file_id IS NOT NULL", job)}
            rep = self.get(check["id"])["report"]
            for k in KINDS:  # descartada não pode continuar nas outras listas
                out = done | (keep if k == kind else set())
                rep["lists"][k] = [i for i in rep["lists"][k] if i["id"] not in out]
            self._q("UPDATE library_checks SET report=? WHERE id=?", json.dumps(rep, ensure_ascii=False), check["id"])
        except Exception as e:
            _log(f"varredura: aprovar {kind}: {type(e).__name__}: {e}")
        finally:
            self._free("")


def confirmed(r: dict) -> bool:
    """O som desta foi conferido por fora (prévia oficial ou AcoustID)? O ID gravado não basta."""
    iss = json.loads(r.get("issues") or "[]")
    return "Som confirmado" in iss or r.get("source") == "acoustid" or \
        any(i.startswith("Confirmado") and "AcoustID" in i for i in iss)


def split_artists(rows: list[dict], root: Path) -> list[dict]:
    """Pastas de artista que só mudam na grafia: 'Jay-Z' e 'JAŸ-Z', 'Black Eyed Peas' e 'The Black Eyed Peas'."""
    count: dict[str, int] = defaultdict(int)
    for r in rows:
        try:
            parts = Path(r["path"]).relative_to(root).parts
        except ValueError:
            continue
        if len(parts) > 1:
            count[parts[0]] += 1
    same = defaultdict(list)
    for name in count:
        k = re.sub(r"^(the|os|as|o|a) (?=\S{3})", "", analyze.key(name)).replace(" ", "")
        if re.search(r"\w{2}", k):
            same[k].append(name)
    return [{"id": 0, "path": " / ".join(f"{n} ({count[n]})" for n in sorted(v, key=lambda n: -count[n])), "text": ""}
            for v in same.values() if len(v) > 1]
