"""Onde o app guarda seus dados (banco, logs)."""
import os
from pathlib import Path

# janela do app (pywebview) quando aberto pelo Tagwise.exe; None no navegador
window = None


def data_dir() -> Path:
    override = os.environ.get("MLO_DATA_DIR") or os.environ.get("TAGWISE_DATA")
    if override:
        base = Path(override)
    else:
        root = Path(os.environ.get("LOCALAPPDATA", Path.home()))
        base, old = root / "Tagwise", root / "MusicLibraryOrganizer"
        if old.is_dir() and not base.exists():  # nome antigo do app: leva os dados junto
            try:
                old.rename(base)
            except OSError:
                base = old
    base.mkdir(parents=True, exist_ok=True)
    return base


# ---------- modo servidor (NAS / Docker) ----------
ROOTS_SEP = os.pathsep  # TAGWISE_ROOTS: "/music:/downloads" no Linux, "D:\\Musica;E:\\Downloads" no Windows


def server() -> bool:
    """Rodando como servidor (sem janela, acessado pelo navegador de outro computador)?"""
    return os.environ.get("TAGWISE_SERVER") == "1"


def password() -> str:
    return os.environ.get("TAGWISE_PASSWORD", "")


def roots() -> list[Path]:
    """Pastas que o app pode ler e escrever no modo servidor (TAGWISE_ROOTS)."""
    raw = os.environ.get("TAGWISE_ROOTS", "")
    return [Path(p.strip()) for p in raw.replace("\n", ROOTS_SEP).split(ROOTS_SEP) if p.strip()]


def allowed(path) -> bool:
    """No desktop tudo pode; no servidor só o que está dentro de uma das pastas permitidas
    (atalhos e ".." são resolvidos antes de comparar)."""
    if not server():
        return True
    try:
        p = Path(path).resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    for r in roots():
        try:
            if p.is_relative_to(r.resolve()):
                return True
        except (OSError, RuntimeError):
            continue
    return False
