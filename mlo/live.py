"""Rastreador em memória do que está sendo processado agora (só visualização; some ao reiniciar).
Indexado pela análise (scan job), para as tarefas seguintes da mesma análise alimentarem o mesmo painel."""
import functools
import sys
import threading
import time
from collections import OrderedDict

STAGES = [("tags", "lendo tags"), ("audio", "lendo áudio"), ("sound", "som"), ("online", "busca online"),
          ("cover", "capa"), ("lyrics", "letra"), ("quality", "qualidade")]
STAGE_ORDER = [s for s, _ in STAGES]
MAX_PER_SCAN = 200
MAX_SCANS = 20
DONE = {"tags": "tags lidas", "audio": "áudio lido", "sound": "som lido", "online": "busca feita",
        "cover": "capa verificada", "lyrics": "letra verificada", "quality": "qualidade verificada"}


def _safe(fn):
    """O painel é só visualização: um erro aqui nunca pode derrubar a tarefa."""
    @functools.wraps(fn)
    def wrap(*a, **k):
        try:
            return fn(*a, **k)
        except Exception as e:
            try:
                print(f"painel ao vivo: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            except Exception:
                pass
            return None
    return wrap


class Live:
    def __init__(self):
        self._lock = threading.Lock()
        self._scans: OrderedDict[int, OrderedDict] = OrderedDict()

    def _entry(self, scan, key, name=None, create=False) -> dict | None:
        d = self._scans.get(scan)
        if d is None:
            if not create:
                return None
            d = self._scans[scan] = OrderedDict()
            while len(self._scans) > MAX_SCANS:
                self._scans.popitem(last=False)
        self._scans.move_to_end(scan)
        e = d.get(key)
        if e is None:
            if not create:
                return None
            e = d[key] = {"key": key, "name": name or str(key), "stages": {}, "verdict": "",
                          "running": True, "t": time.time()}
            if len(d) > MAX_PER_SCAN:  # descarta a mais antiga já terminada (senão a mais antiga)
                old = next((k for k, v in d.items() if not v["running"]), next(iter(d)))
                d.pop(old, None)
        return e

    @_safe
    def begin(self, scan, key, name: str, stage: str) -> None:
        with self._lock:
            e = self._entry(scan, key, name, create=True)
            e["running"], e["verdict"], e["t"] = True, "", time.time()
            e["stages"][stage] = {"stage": stage, "state": "run", "text": ""}

    @_safe
    def step(self, scan, key, stage: str, state: str, text: str = "") -> None:
        with self._lock:
            e = self._entry(scan, key)
            if e is None:  # já saiu do painel (limite): não volta como "rodando"
                return
            old = e["stages"].get(stage)
            e["stages"][stage] = {"stage": stage, "state": state, "text": text or (old["text"] if old else "")}
            e["t"] = time.time()

    @_safe
    def settle(self, scan, key, stage: str, state: str) -> None:
        """Fecha a etapa (ok/bad) só se ninguém a resolveu antes (os textos ricos já vêm com estado)."""
        with self._lock:
            e = self._entry(scan, key)
            if e is None:
                return
            st = e["stages"].get(stage)
            if st is None or st["state"] == "run":
                self.step_locked(e, stage, state)

    @staticmethod
    def step_locked(e, stage, state):
        old = e["stages"].get(stage)
        e["stages"][stage] = {"stage": stage, "state": state, "text": old["text"] if old else ""}
        e["t"] = time.time()

    @_safe
    def finish(self, scan, key, verdict: str = "") -> None:
        with self._lock:
            e = self._entry(scan, key)
            if e is None:
                return
            e["running"], e["t"] = False, time.time()
            if verdict:
                e["verdict"] = verdict

    @_safe
    def end(self, scan, stages=None) -> None:
        """Fim da tarefa (qualquer motivo): o que ficou “rodando” nas etapas dela passa a pulado/terminado."""
        if stages is not None and not stages:
            return
        with self._lock:
            for e in (self._scans.get(scan) or {}).values():
                for st in e["stages"].values():
                    if st["state"] == "run" and (stages is None or st["stage"] in stages):
                        st["state"] = "skip"
                if e["running"] and not any(st["state"] == "run" for st in e["stages"].values()):
                    e["running"] = False

    def snapshot(self, scan, limit: int = 50) -> list[dict]:
        with self._lock:
            d = self._scans.get(scan)
            rows = [{**e, "stages": sorted((dict(s) for s in e["stages"].values()),
                                           key=lambda s: STAGE_ORDER.index(s["stage"]) if s["stage"] in STAGE_ORDER else 99)}
                    for e in (d.values() if d else [])]
        rows.sort(key=lambda r: (not r["running"], -r["t"]))
        return rows[:limit]


LIVE = Live()
