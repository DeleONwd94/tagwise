"""Compara o som das músicas entre si, sem internet: o mesmo som com nomes diferentes = um dos dois está errado.

O ID gravado na música (e o nome dela) pode ser de outra gravação: teste real com 15.924 músicas achou 103
assim, todas com confiança 100. Aqui só se levanta a suspeita; quem decide é a prévia oficial ou o usuário.
"""
import difflib
import re
from collections import Counter, defaultdict

from mlo import analyze

NOTE = analyze.SOUND_NOTE  # começo do aviso: "Mesmo som de: Artista – Título"
SAME_SOUND = 0.90       # parte dos bits iguais (mesma gravação: 0,90 a 1; outra música: ~0,5)
COVER = 0.70            # quanto da música mais curta precisa coincidir
LENGTH = 0.60           # a mais curta tem ao menos isto da mais longa: um álbum inteiro num arquivo não é a faixa
SAME_TITLE = 0.75
BUCKETS = 16            # o índice é feito em partes: 16 mil músicas não enchem a memória do NAS
COMMON = 25             # valor que aparece em mais músicas que isso (silêncio) não diz nada
MIN_HITS = 12
MIN_ITEMS = 120         # ~15 s de som


def candidates(prints: dict, only: set | None = None) -> list[tuple]:
    """Pares que dividem valores exatos da impressão. only = pelo menos uma das duas está neste conjunto.
    Uma parte dos valores por vez e os votos em vetores: com 16 mil músicas o contêiner de 1,5 GB caía."""
    import numpy as np
    ids = list(prints)
    flags = [only is None or i in only for i in ids]
    if not any(flags):
        return []
    codes, votes = np.empty(0, np.int64), np.empty(0, np.int32)  # par (x * n + y) → quantos valores em comum

    def add(new: list) -> None:
        nonlocal codes, votes
        c, n = np.unique(np.array(new, dtype=np.int64), return_counts=True)
        both = np.concatenate([codes, c])
        codes, where = np.unique(both, return_inverse=True)
        votes = np.bincount(where, weights=np.concatenate([votes, n])).astype(np.int32)
    size = len(ids)
    for b in range(BUCKETS):
        parts = [np.unique(p[p % BUCKETS == b]) for p in prints.values()]
        vals = np.concatenate(parts)
        own = np.repeat(np.arange(size, dtype=np.int32), [len(p) for p in parts])
        if only is not None:  # só os valores das músicas escolhidas interessam
            use = np.isin(vals, np.unique(np.concatenate([p for p, f in zip(parts, flags) if f])))
            vals, own = vals[use], own[use]
        del parts
        if not len(vals):
            continue
        order = np.argsort(vals, kind="stable")
        vals, own = vals[order], own[order]
        cuts = np.flatnonzero(np.diff(vals)) + 1
        starts, ends = np.concatenate([[0], cuts]), np.concatenate([cuts, [len(vals)]])
        many = ends - starts
        use = (many > 1) & (many <= COMMON)
        found: list[int] = []
        for s, e in zip(starts[use].tolist(), ends[use].tolist()):
            g = own[s:e].tolist()
            for x in range(len(g)):
                for y in range(x + 1, len(g)):
                    if flags[g[x]] or flags[g[y]]:
                        found.append(g[x] * size + g[y])
            if len(found) > 500_000:
                add(found)
                found = []
        if found:
            add(found)
    return [(ids[c // size], ids[c % size]) for c in codes[votes >= MIN_HITS].tolist()]


def likeness(a, b) -> tuple[float, int]:
    """(parte igual, itens comparados) no melhor alinhamento: a mesma gravação pode começar com mais silêncio."""
    import numpy as np
    where = defaultdict(list)
    for i, v in enumerate(a.tolist()):
        where[v].append(i)
    shifts = Counter(i - j for j, v in enumerate(b.tolist()) for i in where.get(v, ())[:5])
    best = (0.0, 0)
    for off, _ in shifts.most_common(3):
        x, y = a[max(off, 0):], b[max(-off, 0):]
        m = min(len(x), len(y))
        if m < MIN_ITEMS:
            continue
        diff = np.unpackbits(np.bitwise_xor(x[:m], y[:m]).view(np.uint8)).sum()
        best = max(best, (1 - float(diff) / (32 * m), m))
    return best


def same_sound(prints: dict, only: set | None = None) -> list[tuple]:
    """Pares (a, b) que são a mesma gravação em toda a coleção."""
    out = []
    for a, b in candidates(prints, only):
        if min(len(prints[a]), len(prints[b])) < LENGTH * max(len(prints[a]), len(prints[b])):
            continue
        s, m = likeness(prints[a], prints[b])
        if s >= SAME_SOUND and m >= COVER * min(len(prints[a]), len(prints[b])):
            out.append((a, b))
    return out


def _base(title: str | None, artist: str | None = None) -> str:
    """Título sem "Artista - " na frente, parênteses, convidados e o que vem depois de " - "."""
    t = re.sub(r"[\(\[].*?[\)\]]", "", title or "")
    head, dash, rest = t.partition(" - ")
    if dash and rest.strip() and analyze.key(head) and analyze.key(head) == analyze.key(artist):
        t = rest
    t = re.sub(r"(?<=\S)\s(feat|ft|part)\b\.?\s.*", "", t, flags=re.I)
    t = re.sub(r"\s[-–]\s.*", "", t)
    return (analyze.key(t) or analyze.key(title)).replace(" ", "")


def _artists(r: dict) -> set[str]:
    return {k.replace(" ", "") for f in ("artist", "albumartist")
            for x in re.split(r",|;|/|\+| feat\.? | ft\.? | part\.? | x | e | & | and | com ", r.get(f) or "", flags=re.I)
            if (k := analyze.key(x))}


def same_name(a: dict, b: dict) -> bool:
    """Os dois nomes podem ser da mesma música? Grafia, convidados e versão não contam como diferença."""
    x, y = _base(a.get("title"), a.get("artist")), _base(b.get("title"), b.get("artist"))
    if not x or not y:
        return True  # sem título não há o que contradizer
    if not (x in y or y in x or difflib.SequenceMatcher(None, x, y).ratio() >= SAME_TITLE):
        return False
    aa, ab = _artists(a), _artists(b)
    return not aa or not ab or any(p in q or q in p for p in aa for q in ab)


def suspects(rows: dict[int, dict], pairs: list[tuple]) -> dict[int, list[dict]]:
    """id → as outras músicas com o mesmo som e outro nome. Se num grupo um nome aparece em mais pastas que o
    outro, só o nome da minoria é suspeito; empatado, os dois são."""
    near = defaultdict(set)
    for a, b in pairs:
        near[a].add(b)
        near[b].add(a)
    out = {}
    for i, others in near.items():
        bad = [o for o in others if not same_name(rows[i], rows[o])]
        if not bad:
            continue
        good = [o for o in others if o not in bad]

        def places(ids):
            return len({str(rows[o]["path"]).replace("\\", "/").rpartition("/")[0] for o in ids})
        if places([i, *good]) > places(bad):
            continue
        out[i] = [rows[o] for o in sorted(bad)]
    return out


def note(other: dict) -> str:
    return f"{NOTE}: {other.get('artist') or '?'} – {other.get('title') or '?'}"
