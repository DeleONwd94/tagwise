"""Reconhecimento pelo som (AcoustID), como no Picard.

O fpcalc (Chromaprint, com FFmpeg embutido) gera a "impressão digital" do áudio; o AcoustID diz
de que gravação ela é. Funciona mesmo sem nenhuma tag ou com nome "faixa01.mp3". Precisa de uma
chave do próprio usuário (grátis em acoustid.org) — o app não usa chave do desenvolvedor.
A cobertura de música brasileira é baixa; para internacionais funciona bem.
"""
import base64
import json
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx

from mlo import online

API = "https://api.acoustid.org/v2/lookup"
RATE = online.Rate(3)  # limite do AcoustID: 3 pedidos por segundo
MIN_SCORE = 0.8
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0  # não abrir janela preta
_LOW_PRIORITY = 0x00004000 if sys.platform == "win32" else 0  # não deixa o computador lento


def fpcalc_path() -> str | None:
    cands = []
    if getattr(sys, "frozen", False):  # app instalado: vai junto no pacote
        cands.append(Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "fpcalc.exe")
    cands.append(Path(__file__).resolve().parent.parent / "tools" / "fpcalc.exe")
    for c in cands:
        if c.is_file():
            return str(c)
    return shutil.which("fpcalc")


def _run(path: Path, length: int = 120) -> subprocess.CompletedProcess | None:
    exe = fpcalc_path()
    if not exe:
        return None
    return subprocess.run([exe, "-json", "-length", str(length), str(path)], capture_output=True,
                          timeout=180, creationflags=_NO_WINDOW)


def compute(path: Path) -> tuple[float, str]:
    """(duração, impressão digital) dos primeiros 2 minutos."""
    r = _run(path)
    if r is None:
        raise RuntimeError("fpcalc não encontrado")
    d = json.loads(r.stdout.decode("utf-8", "replace") or "{}")
    if not d.get("fingerprint"):
        raise RuntimeError("não foi possível ler o áudio")
    return float(d.get("duration") or 0), d["fingerprint"]


# Itens do fingerprint bruto nos primeiros 120 s. Medido com fpcalc 1.5 (`-raw -length 120`) num wav de
# 150 s: len(raw) = 948 (~0,1266 s por item; a leitura inteira deu 1190). Os 948 primeiros itens da leitura inteira são idênticos aos da de 120 s (0 diferentes).
ITEMS_PER_120S = 948


def _pack(values: Sequence[int], bits: int) -> bytes:
    """Empacota inteiros de `bits` bits em bytes, do bit menos significativo para o mais (como o Chromaprint)."""
    out = bytearray()
    acc = n = 0
    for v in values:
        acc |= v << n
        n += bits
        while n >= 8:
            out.append(acc & 0xFF)
            acc >>= 8
            n -= 8
    if n:
        out.append(acc & 0xFF)
    return bytes(out)


def compress(raw: Sequence[int], algorithm: int = 1) -> str:
    """Fingerprint bruto (números de 32 bits) -> texto base64 que o AcoustID aceita (FingerprintCompressor do Chromaprint)."""
    normal: list[int] = []
    exceptional: list[int] = []
    prev = 0
    for item in raw:
        item = int(item) & 0xFFFFFFFF
        x = item ^ prev
        prev = item
        bit = last = 0
        while x:
            bit += 1
            if x & 1:
                v = bit - last
                last = bit
                normal.append(min(v, 7))
                if v >= 7:
                    exceptional.append(v - 7)
            x >>= 1
        normal.append(0)
    n = len(raw)
    head = bytes([algorithm, (n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF])
    return base64.urlsafe_b64encode(head + _pack(normal, 3) + _pack(exceptional, 5)).decode().rstrip("=")


def from_raw(raw: bytes, duration: float) -> tuple[float, str]:
    """(duração, impressão dos primeiros 2 min) a partir do som já guardado: sem ler o áudio de novo."""
    import numpy as np
    return float(duration or 0), compress(np.frombuffer(raw, np.uint32)[:ITEMS_PER_120S])


def compute_all(path: Path) -> tuple[float, str, bytes]:
    """UMA leitura do áudio: (duração, impressão AcoustID de 2 min, som inteiro em uint32 como sound.raw)."""
    import numpy as np
    exe = fpcalc_path()
    if not exe:
        raise RuntimeError("fpcalc não encontrado")
    r = subprocess.run([exe, "-raw", "-json", "-length", "0", str(path)], capture_output=True, timeout=300,
                       creationflags=_NO_WINDOW | _LOW_PRIORITY)
    try:
        d = json.loads(r.stdout.decode("utf-8", "replace") or "{}")
    except ValueError:
        d = {}
    if not d.get("fingerprint"):
        raise RuntimeError("não foi possível ler o áudio")
    arr = (np.array(d["fingerprint"], dtype=np.int64) & 0xFFFFFFFF).astype(np.uint32)
    return float(d.get("duration") or 0), compress(arr[:ITEMS_PER_120S]), arr.tobytes()


def decodes(path: Path) -> bool | None:
    """O FFmpeg consegue decodificar o arquivo? None se não deu para testar."""
    try:
        r = _run(path, 0)  # 0 = a música inteira
    except Exception:
        return None
    if r is None:
        return None
    return r.returncode == 0 and b"ERROR" not in r.stderr


META = "recordings releasegroups releases tracks compress sources"
MAX_DUR_DIFF = 7  # segundos de diferença aceitos entre o arquivo e a gravação
BATCH = 10  # arquivos por rodada de lookup_many (o AcoustID NÃO tem pedido em lote: é um pedido por impressão)


def _rg_pick(rgs: list[dict]) -> dict:
    """Grupo de lançamento para o álbum: primeiro Album sem tipo secundário, senão o primeiro."""
    return next((g for g in rgs if g.get("type") == "Album" and not g.get("secondarytypes")),
                rgs[0] if rgs else {})


def rank(results: list[dict], duration: float) -> list[dict]:
    """Ordena as gravações do AcoustID como o Picard: descarta duração muito diferente, pesa pelo
    número de fontes (usuários que ligaram a impressão à gravação) e junta resultados repetidos."""
    found: dict[str, tuple[dict, float]] = {}  # id -> (gravação, maior score)
    for res in results or []:
        score = res.get("score", 0)
        if score < MIN_SCORE:
            continue
        for rec in res.get("recordings") or []:
            if not rec.get("title") or not rec.get("id"):
                continue
            d = rec.get("duration")
            if duration and d and abs(float(d) - float(duration)) > MAX_DUR_DIFF:
                continue
            if rec["id"] not in found or score > found[rec["id"]][1]:
                found[rec["id"]] = (rec, score)
    if not found:
        return []

    def srcs(rec):
        return int(rec.get("sources") or 1)

    best = max(srcs(r) for r, _ in found.values())
    hits = []
    for rec, score in found.values():
        if srcs(rec) * 3 < best:
            continue
        artists = rec.get("artists") or []
        artist = "".join(a.get("name", "") + (a.get("joinphrase") or "") for a in artists) or None
        rgs = rec.get("releasegroups") or []
        rg = _rg_pick(rgs)
        clean = rg.get("type") == "Album" and not rg.get("secondarytypes")
        hits.append(({"source": "acoustid", "id": rec["id"], "title": rec["title"], "artist": artist,
                      "album": rg.get("title"), "albumartist": artist, "duration": rec.get("duration"),
                      "score": score, "sources": srcs(rec),
                      "releasegroups": [{"id": g.get("id"), "type": g.get("type"),
                                         "secondarytypes": g.get("secondarytypes") or [],
                                         "title": g.get("title")} for g in rgs],
                      "link": f"https://musicbrainz.org/recording/{rec['id']}"}, clean))
    hits.sort(key=lambda t: (-t[0]["sources"], -t[0]["score"], not t[1]))
    return [h for h, _ in hits]


class KeyRejected(ValueError):
    """O AcoustID recusou a chave: todos os pedidos falhariam igual."""


KEY_ERRORS = (4, 6)  # 4 = invalid API key, 6 = invalid user API key


def _post(data: dict, key: str | None) -> dict:
    RATE.wait()
    r = online.client().post(API, data={"client": key or online.KEYS.get("acoustid_key", ""),
                                        "meta": META, **data})
    code = getattr(r, "status_code", 200)
    if code == 429 or code >= 500:
        r.raise_for_status()  # instável: deixa o retrying tentar de novo (erros 4xx trazem JSON próprio)
    d = r.json()
    if d.get("status") != "ok":
        err = d.get("error") or {}
        msg = err.get("message", "erro AcoustID")
        if err.get("code") in KEY_ERRORS or "api key" in str(msg).lower():
            raise KeyRejected(msg)
        raise ValueError(msg)
    return d


def _best(ranked: list[dict]) -> dict | None:
    if not ranked:
        return None
    return {**ranked[0], "alternatives": ranked[1:6]}


def lookup(duration: float, fp: str, key: str | None = None) -> dict | None:
    """Melhor gravação para a impressão digital, como um resultado de busca (ou None)."""
    d = _post({"duration": str(int(duration)), "fingerprint": fp}, key)
    return _best(rank(d.get("results") or [], duration))


def lookup_many(items: list[tuple[float, str]], key: str | None = None) -> list[dict | None]:
    """Vários arquivos, na ordem da entrada. O AcoustID responde uma impressão por pedido (não existe
    lote), então são pedidos simples em sequência, respeitando o limite de 3 por segundo (RATE)."""
    out: list[dict | None] = [None] * len(items)
    for i, (dur, fp) in enumerate(items):
        data = {"duration": str(int(dur)), "fingerprint": fp}
        try:
            d = online.retrying(lambda: _post(data, key))
        except httpx.HTTPError:
            continue  # este não respondeu (mesmo com novas tentativas): fica sem resultado, os outros seguem
        except ValueError as e:  # resposta de erro só deste (ex.: impressão inválida): os outros seguem
            if isinstance(e, KeyRejected) or "api key" in str(e).lower():
                raise  # chave recusada: todos falhariam igual, para com a mensagem clara
            print(f"AcoustID: item {i + 1} de {len(items)}: {e}", file=sys.stderr, flush=True)
            continue
        out[i] = _best(rank(d.get("results") or [], dur))
    return out


def identify(path: Path) -> dict | None:
    """Só rede/CPU (roda em paralelo)."""
    dur, fp = compute(path)
    return lookup(dur, fp)


def test_key(key: str) -> str:
    """'' se a chave funciona, senão a mensagem de erro."""
    try:
        RATE.wait()
        d = online.client().get(API, params={"client": key, "trackid": "9ff43b6a-4f16-427c-93c2-92307ca505e0"}).json()
    except Exception as e:
        return str(e) or type(e).__name__
    if d.get("status") == "ok":
        return ""
    err = (d.get("error") or {})
    return "chave recusada" if err.get("code") in (4, 5) else err.get("message", "erro")
