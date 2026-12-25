"""Tempo: cronômetro das tarefas e estimativas.

A estimativa antes de começar usa o histórico deste computador (quanto cada música levou nas últimas
vezes); sem histórico, usa médias medidas em testes reais. Durante a tarefa vale o ritmo atual.
"""
import json
import sqlite3
import statistics
import time
from collections import deque

# segundos por item, medidos nos testes de novembro de 2026
DEFAULTS = {
    "scan": 0.03, "scan:nas": 0.02,
    "identify:fast": 0.75, "identify:full": 3.5, "confirm": 2.5, "albums": 1.9,
    "quality": 0.04, "quality:nas": 0.08, "fingerprint": 0.35, "lyrics": 0.6, "sound": 0.06, "sound:nas": 0.2, "covers": 0.8,
    "organize:copy": 0.1, "organize:copy:nas": 0.5, "organize:move": 0.06, "organize:move:nas": 0.06,
    "undo": 0.05,
}
WINDOW = 90  # ritmo atual: últimos 90 s


class Timer:
    """Tempo trabalhado (não conta o tempo em pausa) e ritmo atual de uma tarefa."""

    def __init__(self, before: float = 0.0):
        self._acc = before or 0.0
        self._t0: float | None = time.monotonic()
        self._marks: deque = deque()

    def elapsed(self) -> float:
        return self._acc + (time.monotonic() - self._t0 if self._t0 is not None else 0)

    def pause(self) -> None:
        if self._t0 is not None:
            self._acc, self._t0 = self.elapsed(), None

    def resume(self) -> None:
        if self._t0 is None:
            self._t0 = time.monotonic()

    def mark(self, done: int) -> None:
        now = self.elapsed()
        if done == 0:
            self._marks.clear()
        if not self._marks or now - self._marks[-1][0] >= 0.5:
            self._marks.append((now, done))
        while len(self._marks) > 2 and now - self._marks[0][0] > WINDOW:
            self._marks.popleft()

    def rate(self) -> float | None:
        """Segundos por item agora; None enquanto não dá para saber."""
        if len(self._marks) < 2:
            return None
        (t0, d0), (t1, d1) = self._marks[0], self._marks[-1]
        if t1 - t0 < 4 or d1 - d0 < 3:
            return None
        return (t1 - t0) / (d1 - d0)


def _key(kind: str, params: dict, remote: bool) -> str:
    k = kind
    if kind == "identify":
        return "identify:fast" if params.get("fast") else "identify:full"
    if kind == "organize":
        k = f"organize:{params.get('mode', 'copy')}"
    if remote and k + ":nas" in DEFAULTS:
        k += ":nas"
    return k


def per_item(conn: sqlite3.Connection, kind: str, params: dict | None = None, remote: bool = False) -> float:
    """Segundos por item: mediana das últimas 5 tarefas iguais neste computador, ou a média padrão."""
    want = _key(kind, params or {}, remote)
    seen = []
    for r in conn.execute("SELECT total, done, elapsed, params FROM jobs WHERE kind=? AND status='completed' "
                          "AND elapsed > 0 AND total >= 10 AND errors*5 < total ORDER BY id DESC LIMIT 40", (kind,)):
        try:
            p = json.loads(r["params"] or "{}")
        except ValueError:
            continue
        if _key(kind, p, bool(p.get("remote"))) == want:
            seen.append(r["elapsed"] / r["total"])
        if len(seen) == 5:
            break
    return statistics.median(seen) if seen else DEFAULTS.get(want, 0.5)


def left(conn: sqlite3.Connection, job: dict, timer: Timer | None) -> float | None:
    """Segundos que faltam, ou None se ainda não se sabe quantos itens são."""
    if not job["total"]:
        return None
    rest = max(0, job["total"] - job["done"])
    rate = timer.rate() if timer else None
    if rate is None:
        p = json.loads(job.get("params") or "{}")
        rate = per_item(conn, job["kind"], p, bool(p.get("remote")))
    return rest * rate


def fmt(seconds: float | None) -> str:
    """75 -> '1 min 15 s'"""
    if seconds is None:
        return "calculando…"
    s = int(round(seconds))
    if s < 1:
        return "menos de 1 s"
    if s < 60:
        return f"{s} s"
    if s < 600:
        return f"{s // 60} min" + (f" {s % 60:02d} s" if s % 60 else "")
    if s < 3600:
        return f"{round(s / 60)} min"
    m = round(s / 60)
    return f"{m // 60} h" + (f" {m % 60:02d} min" if m % 60 else "")
