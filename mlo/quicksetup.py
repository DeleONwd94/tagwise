"""Configuração rápida: a pessoa escolhe UMA pasta e o Tagwise cria e configura o resto (entrada, biblioteca,
para revisar, descarte e lixeira). Nada é movido nem apagado aqui: só pastas novas, vazias."""
import os
import uuid
from pathlib import Path

from mlo import config, discard, i18n, organize, scanner

NAMES = {"library": {"pt": "Biblioteca", "en": "Library", "es": "Biblioteca"},
         "inbox": {"pt": "Entrada", "en": "Inbox", "es": "Entrada"}}


class SetupError(ValueError):
    """Mensagem para mostrar na tela."""


def name(kind: str) -> str:
    return NAMES[kind].get(i18n.lang(), NAMES[kind]["en"])


def suggest() -> dict:
    """O que já vem preenchido: no servidor as pastas montadas; no PC uma pasta nova do usuário."""
    if not config.server():
        return {"base": str(Path.home() / "Tagwise"), "library": "", "inbox": ""}
    roots = config.roots()
    if len(roots) < 2:
        return {"base": str(roots[0]) if roots else "", "library": "", "inbox": ""}
    # biblioteca e entrada montadas em separado (ex.: app do TrueNAS): usa as duas como estão
    inbox = next((r for r in roots if r.name.lower() in ("inbox", "entrada", "downloads")), roots[1])
    lib = next((r for r in roots if r != inbox and r.name.lower() in ("library", "biblioteca", "music")),
               next(r for r in roots if r != inbox))
    return {"base": str(inbox), "library": str(lib), "inbox": str(inbox)}


def plan(base: str, library: str = "", inbox: str = "") -> dict[str, Path]:
    """Pastas que serão usadas. A entrada só existe no servidor (é a pasta vigiada)."""
    def clean(v):
        return str(v or "").strip().strip('"')
    if not clean(base):
        raise SetupError("Escolha a pasta principal.")
    b = Path(clean(base))
    lib = Path(clean(library)) if clean(library) else b / name("library")
    out = {"base": b, "library": lib, "discard": b / scanner.special_name("discard", b)}
    if config.server():
        out["inbox"] = Path(clean(inbox)) if clean(inbox) else b / name("inbox")
        out["review"] = b / scanner.special_name("review", b)
    if discard.is_network(b):  # em disco local, Apagar usa a Lixeira do Windows
        out["trash"] = b / scanner.special_name("trash", b)
    if not all(p.is_absolute() for p in out.values()):
        raise SetupError("Use o caminho completo da pasta.")
    if not all(config.allowed(p) for p in out.values()):
        raise SetupError("Pasta fora das pastas permitidas")
    if organize.inside(b, lib) or organize._same_name(b) == organize._same_name(lib):
        raise SetupError("A pasta principal não pode ficar dentro da biblioteca. Escolha a pasta de cima.")
    if "inbox" in out and (organize.inside(lib, out["inbox"]) or organize.inside(out["inbox"], lib)
                           or organize._same_name(lib) == organize._same_name(out["inbox"])):
        raise SetupError("A pasta de entrada e a biblioteca precisam ser separadas.")
    return out


def create(folders: dict[str, Path]) -> None:
    """Cria o que falta e confere se dá para gravar em cada uma."""
    for key, p in folders.items():
        try:
            if key == "trash":
                discard.mark_trash(p)
            else:
                p.mkdir(parents=True, exist_ok=True)
            probe = p / f".tagwise-{uuid.uuid4().hex}"
            probe.touch()
            probe.unlink()
        except OSError:
            if config.server() and hasattr(os, "getuid"):
                raise SetupError(f"O Tagwise não consegue gravar em {p}. Ele roda como usuário {os.getuid()}:{os.getgid()}: "
                                 "ajuste PUID e PGID para o dono da pasta e recrie o contêiner.")
            raise SetupError(f"O Tagwise não consegue gravar em {p}. Escolha outra pasta.")


def values(folders: dict[str, Path], auto: bool) -> dict:
    """As configurações que saem das pastas escolhidas."""
    v = {"setup_done": True, "setup_base": str(folders["base"]), "default_dest": str(folders["library"]),
         "discard_dir": str(folders["discard"])}
    if "trash" in folders:
        v["trash_dir"] = str(folders["trash"])
    if "inbox" in folders:
        v.update(auto_watch=str(folders["inbox"]), auto_dest=str(folders["library"]),
                 auto_hold=str(folders["base"]), auto_enabled=bool(auto))
    return v


def pending(s: dict, has_jobs: bool) -> bool:
    """Mostrar o cartão? Só para quem nunca usou nem configurou o app."""
    return not (s["setup_done"] or s["default_dest"] or s["auto_watch"] or has_jobs)
