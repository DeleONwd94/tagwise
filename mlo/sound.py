"""Impressão digital do som: guardada na análise e comparada com a prévia de 30 s das fontes.

Teste real (20 músicas): mesma gravação fica entre 0,02 e 0,10; outra música, acima de 0,40.
"""
import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path

LIMIT = 0.15     # até aqui é a mesma gravação
MIN_CLIP = 60    # ~8 s; menos que isso não dá para confiar
_LOW_PRIORITY = 0x00004000 if os.name == "nt" else 0  # não deixa o computador lento para o usuário
_clips: dict[str, bytes] = {}
_lock = threading.Lock()


def raw(path: Path, length: int = 0) -> bytes:
    """Impressão digital em números de 32 bits (0 = música inteira). ~33 bytes por segundo de música."""
    import numpy as np
    from mlo import fingerprint  # aqui dentro: fingerprint importa online, que importa este
    exe = fingerprint.fpcalc_path()
    if not exe:
        raise FileNotFoundError("fpcalc não encontrado")
    r = subprocess.run([exe, "-raw", "-json", "-length", str(length), str(path)], capture_output=True, timeout=300,
                       creationflags=fingerprint._NO_WINDOW | _LOW_PRIORITY)
    try:
        fp = json.loads(r.stdout.decode("utf-8", "replace") or "{}").get("fingerprint")
    except ValueError:
        fp = None
    if not fp:
        raise RuntimeError("não foi possível ler o áudio")
    return (np.array(fp, dtype=np.int64) & 0xFFFFFFFF).astype(np.uint32).tobytes()


def distance(song: bytes | None, clip: bytes | None) -> float | None:
    """0 = o trecho está na música; ~0,5 = outra música; None = não dá para comparar."""
    import numpy as np
    if not song or not clip:
        return None
    a, b = np.frombuffer(song, np.uint32), np.frombuffer(clip, np.uint32)
    n = len(b)
    if n < MIN_CLIP or len(a) < n or len(np.unique(b)) < 20:
        return None
    pop = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)
    best = 32 * n
    windows = np.lib.stride_tricks.sliding_window_view(a, n)
    for i in range(0, len(windows), 2000):  # em blocos: um set de 2 horas não enche a memória
        x = np.bitwise_xor(windows[i:i + 2000], b)
        bits = sum(pop[(x >> s) & 0xFF].sum(axis=1, dtype=np.int64) for s in (0, 8, 16, 24))
        best = min(best, int(bits.min()))
    return best / (32 * n)


def preview(url: str) -> bytes | None:
    """Impressão da prévia (com cache). None se não deu para baixar ou ler."""
    from mlo import online
    with _lock:
        if url in _clips:
            return _clips[url]
    tmp = None
    try:
        r = online.client().get(url)
        r.raise_for_status()
        fd, tmp = tempfile.mkstemp(suffix=".m4a" if ".m4a" in url else ".mp3")
        with os.fdopen(fd, "wb") as f:
            f.write(r.content)
        fp = raw(Path(tmp))
    except Exception:
        return None  # falha não fica no cache: a próxima busca tenta de novo
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    with _lock:
        if len(_clips) > 500:
            _clips.clear()
        _clips[url] = fp
    return fp
