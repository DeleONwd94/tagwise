"""Processamento em paralelo sem sobrecarregar o computador.

Várias músicas são lidas ao mesmo tempo (no NAS a espera da rede domina; no PC o disco
e a CPU). Um "guarda" mede o uso total de CPU e memória do computador e, passando de
90%, segura novas tarefas até baixar. O banco continua sendo gravado por uma só thread.
"""
import os
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

try:
    import psutil
except ImportError:  # sem psutil: paralelo continua, só sem o limite medido
    psutil = None

LIMIT = 90.0


class Guard:
    """Diz se o computador está ocupado demais (CPU ou memória >= limite)."""

    def __init__(self, limit: float = LIMIT):
        self.limit = limit
        self._last = 0.0
        self._busy = False
        self._lock = threading.Lock()
        if psutil:
            psutil.cpu_percent(interval=None)  # a 1ª leitura sempre volta 0

    def busy(self) -> bool:
        if psutil is None:
            return False
        now = time.monotonic()
        with self._lock:
            if now - self._last >= 0.5:
                self._last = now
                try:
                    self._busy = (psutil.cpu_percent(interval=None) >= self.limit
                                  or psutil.virtual_memory().percent >= self.limit)
                except Exception:
                    self._busy = False
            return self._busy


def spinning_disk(path) -> bool:
    """A pasta fica num HD comum (disco girando)? Ler muitos arquivos juntos nele é mais lento."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        drive = os.path.splitdrive(os.path.abspath(path))[0]
        if len(drive) != 2:
            return False
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = wintypes.HANDLE
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                      ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k.CreateFileW("\\\\.\\" + drive, 0, 3, None, 3, 0, None)
        if h in (None, wintypes.HANDLE(-1).value):
            return False
        try:
            query = (wintypes.DWORD * 3)(7, 0, 0)  # StorageDeviceSeekPenaltyProperty
            out = (ctypes.c_ubyte * 12)()
            got = wintypes.DWORD()
            ok = k.DeviceIoControl(h, 0x2D1400, query, 12, out, 12, ctypes.byref(got), None)
            return bool(ok and out[8])
        finally:
            k.CloseHandle(h)
    except Exception:
        return False


def workers(remote: bool, kind: str = "io", spinning: bool = False) -> int:
    """Quantas tarefas ao mesmo tempo. Medido num Ryzen de 16 threads com SSD: som+qualidade sobe de 4 para
    40 músicas/s com 16 juntas e não melhora depois. O Guard reduz se CPU ou memória passarem do limite."""
    n = os.cpu_count() or 4
    if spinning and not remote:
        return min(4, n)
    if kind == "cpu":  # no NAS a espera da rede domina: mais tarefas; o Guard segura a CPU em 90%
        return 16 if remote else max(1, min(n, 32))
    return 16 if remote else max(2, min(n, 8))


def pmap(items, fn, n_workers: int, gate=None, guard: Guard | None = None):
    """Roda fn(item) em paralelo e devolve (item, resultado, erro) conforme ficam prontos.

    - gate(): "go" continua, "wait" segura novos envios (pausado), "stop" para de enviar
      (cancelado). Os que já estavam rodando terminam e também são devolvidos.
    - guard: se o computador passar do limite, reduz o número de tarefas simultâneas até 1.
    """
    guard = guard or Guard()
    it = iter(items)
    allowed = min(2, n_workers)  # começa devagar e sobe enquanto o computador aguenta
    pending = {}
    exhausted = False
    checked = 0.0
    with ThreadPoolExecutor(max_workers=n_workers) as ex:
        while True:
            state = gate() if gate else "go"
            if state == "stop":
                exhausted = True
            elif state == "go" and not exhausted:
                if guard.busy():  # reduz uma vez por medição (a cada 0,5 s), não a cada música que termina
                    if time.monotonic() - checked >= 0.5:
                        checked = time.monotonic()
                        allowed = max(1, allowed - max(1, allowed // 4))
                elif allowed < n_workers:
                    allowed += 1
                while len(pending) < allowed:
                    try:
                        item = next(it)
                    except StopIteration:
                        exhausted = True
                        break
                    pending[ex.submit(fn, item)] = item
            if not pending:
                if exhausted:
                    return
                time.sleep(0.2)  # pausado: espera
                continue
            done, _ = wait(pending, timeout=0.5, return_when=FIRST_COMPLETED)
            for f in done:
                item = pending.pop(f)
                try:
                    yield item, f.result(), None
                except Exception as e:  # um item com problema não derruba os outros
                    yield item, None, e
