"""Descartar, lixeira e apagar (v1.2.0.1). Nada aqui roda sem o usuário pedir e confirmar na tela."""
import os
from pathlib import Path

from mlo import config, organize


MARKER = ".tagwise-lixeira"  # marca de que a pasta é uma lixeira do Tagwise (sem ela não se esvazia)
DRIVE_FIXED = 3


def drive_type(path: Path) -> int:
    """Tipo da unidade (Windows GetDriveTypeW): 3 = disco fixo, 2 = removível, 4 = rede... 0 fora do Windows."""
    if os.name != "nt":
        return 0
    try:
        import ctypes
        s = str(Path(path).resolve())
        if s.startswith("\\\\"):
            return 4
        buf = ctypes.create_unicode_buffer(1024)  # raiz do volume (também de pasta montada em outra pasta)
        if not ctypes.windll.kernel32.GetVolumePathNameW(s, buf, len(buf)) or not buf.value:
            return 0
        return int(ctypes.windll.kernel32.GetDriveTypeW(buf.value))
    except Exception:
        return 0


def use_recycle(path: Path) -> bool:
    """A Lixeira do Windows só é segura em disco fixo: em pendrive/cartão (sem lixeira) o arquivo sumiria de vez."""
    return not is_network(path) and drive_type(path) == DRIVE_FIXED


def is_network(path: Path) -> bool:
    """Caminho de rede (\\\\servidor\\..., unidade mapeada)? No modo servidor sempre: nunca usa a Lixeira do Windows."""
    return config.server() or organize.is_remote(Path(path))


def sidecars(path: Path) -> list[Path]:
    """Letras (.lrc/.txt) com o mesmo nome da música, sem diferenciar maiúsculas."""
    path = Path(path)
    try:
        names = os.listdir(path.parent)
    except OSError:
        return []
    want = {(path.stem + e).casefold() for e in organize.LYRIC_EXTS}
    return [path.parent / n for n in names if n.casefold() in want]


def recycle(paths: list[Path]) -> list[tuple[Path, str | None]]:
    """Lixeira do Windows (com desfazer pelo Windows). Só para caminho local. Erro por arquivo."""
    out: list[tuple[Path, str | None]] = []
    if os.name != "nt":
        return [(Path(p), "A Lixeira do Windows só existe no Windows") for p in paths]
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort),
                    ("fAnyOperationsAborted", wintypes.BOOL), ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", wintypes.LPCWSTR)]
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 4, 16, 64, 1024
    FOF_WANTNUKEWARNING = 0x4000  # se não der para ir para a lixeira, não apaga em silêncio
    for p in paths:
        p = Path(p)
        if not p.exists():
            out.append((p, "O arquivo não existe mais"))
            continue
        op = SHFILEOPSTRUCTW()
        op.wFunc = FO_DELETE
        op.pFrom = str(p.resolve()) + "\0\0"
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING
        code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if code or op.fAnyOperationsAborted or p.exists():
            out.append((p, f"Não foi possível enviar para a Lixeira (código {code})"))
        else:
            out.append((p, None))
    return out


def delete_forever(paths: list[Path]) -> list[tuple[Path, str | None]]:
    """Apaga de vez (sem volta) cada música e as letras do mesmo nome."""
    out: list[tuple[Path, str | None]] = []
    for p in paths:
        p = Path(p)
        try:
            sides = sidecars(p)
            os.remove(p)  # primeiro a música: se falhar, a letra não fica órfã
            for side in sides:
                os.remove(side)
            out.append((p, None))
        except OSError as e:
            out.append((p, f"{type(e).__name__}: {e}"))
    return out


def _is_link(path) -> bool:
    """Link simbólico, junção de diretório ou qualquer ponto de reanálise: nunca se entra nem se segue."""
    try:
        if os.path.islink(path):
            return True
        st = os.lstat(path)
    except OSError:
        return True  # na dúvida, não mexe
    return bool(getattr(st, "st_file_attributes", 0) & 0x400) or bool(getattr(os.path, "isjunction", lambda p: False)(path))


def _files_in(trash_dir: Path):
    """Arquivos reais dentro da lixeira (sem entrar em links/junções; só a marca do topo é ignorada)."""
    stack = [Path(trash_dir)]
    while stack:
        d = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            p = Path(e.path)
            if _is_link(p):
                continue
            if e.is_dir(follow_symlinks=False):
                stack.append(p)
            elif not (d == Path(trash_dir) and e.name == MARKER):
                yield p


def trash_usage(trash_dir: Path) -> tuple[int, int]:
    n = size = 0
    for p in _files_in(trash_dir):
        try:
            size += p.stat().st_size
            n += 1
        except OSError:
            continue
    return n, size


def _norm(p) -> Path:
    p = Path(p)
    try:
        return p.resolve()
    except OSError:
        return Path(os.path.abspath(p))


def _inside(a: Path, b: Path) -> bool:
    """a é b ou está dentro de b?"""
    a, b = os.path.normcase(str(a)), os.path.normcase(str(b))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def folder_problem(path: Path, protected: list[Path], others: list[Path] = ()) -> str | None:
    """Pasta de descarte/lixeira segura? Não pode ser, conter ou ficar dentro da biblioteca, da pasta vigiada,
    de uma pasta analisada ou da outra pasta (descarte x lixeira). Exceção: ficar dentro de uma pasta
    analisada/vigiada com nome _Descarte/_LIXEIRA (o scanner pula essas pastas)."""
    from mlo.scanner import HIDDEN_DIRS
    p = _norm(path)
    if str(p).strip() in ("", ".") or p.parent == p:
        return "Pasta inválida (vazia ou raiz de uma unidade)"
    for o in others:
        o = _norm(o)
        if _inside(p, o) or _inside(o, p):
            return "A pasta de descarte e a da lixeira não podem ser a mesma nem ficar uma dentro da outra"
    for r in protected:
        if not str(r).strip() or str(r) == ".":
            continue
        r = _norm(r)
        if _inside(r, p):
            return "Essa pasta contém a biblioteca, a pasta vigiada ou uma pasta analisada"
        if _inside(p, r) and not (p != r and p.name in HIDDEN_DIRS):
            return "Essa pasta fica dentro da biblioteca, da pasta vigiada ou de uma pasta analisada"
    return None


def mark_trash(trash_dir: Path) -> None:
    """Cria a pasta da lixeira com a marca que autoriza esvaziá-la."""
    trash_dir = Path(trash_dir)
    trash_dir.mkdir(parents=True, exist_ok=True)
    (trash_dir / MARKER).write_text("Lixeira do Tagwise. Esvaziar lixeira apaga tudo aqui dentro.\n", encoding="utf-8")


def _refuse(trash_dir: Path, protected: list[Path] = (), others: list[Path] = ()) -> str | None:
    if not str(trash_dir).strip() or str(trash_dir) in (".", ""):
        return "Pasta da lixeira não definida"
    p = _norm(trash_dir)
    if p.parent == p or str(p) == p.anchor:
        return "A lixeira não pode ser a raiz de uma unidade"
    if config.server():
        for r in config.roots():
            r = _norm(r)
            if p == r or _inside(r, p):
                return "A lixeira não pode ser uma pasta permitida nem estar acima dela"
    why = folder_problem(p, list(protected), list(others))
    if why:
        return why
    if trash_dir.is_dir() and not (trash_dir / MARKER).is_file():
        return "Essa pasta não tem a marca de lixeira do Tagwise"
    return None


def empty_trash(trash_dir: Path, protected: list[Path] = (), others: list[Path] = ()) -> int:
    """Apaga tudo dentro da lixeira (sem volta) e devolve quantos arquivos foram mesmo removidos."""
    why = _refuse(Path(trash_dir), protected, others)
    if why:
        raise ValueError(why)
    trash_dir = Path(trash_dir)
    if not trash_dir.is_dir():
        return 0
    return _clear(trash_dir, trash_dir)


def _clear(d: Path, top: Path) -> int:
    """Apaga o conteúdo de d. Links e junções são só desligados (o destino deles não é tocado)."""
    n = 0
    try:
        entries = list(os.scandir(d))
    except OSError:
        return 0
    for e in entries:
        p = Path(e.path)
        if _is_link(p):
            try:
                os.rmdir(p) if (os.name == "nt" and os.path.isdir(p)) else os.unlink(p)
            except OSError:
                pass
        elif e.is_dir(follow_symlinks=False):
            n += _clear(p, top)
            try:
                p.rmdir()
            except OSError:
                pass
        elif not (d == top and e.name == MARKER):
            try:
                p.unlink()
                n += 1
            except OSError:
                continue
    return n
