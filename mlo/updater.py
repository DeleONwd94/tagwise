"""Procura versão nova nas Releases do GitHub e instala o Tagwise-Setup.exe."""
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

from mlo import __version__

# repositório público onde ficam os instaladores (as Releases)
UPDATE_REPO = os.environ.get("TAGWISE_UPDATE_REPO", "DeleONwd94/tagwise-releases")
_cache: dict = {}


def frozen() -> bool:
    """True quando roda pelo Tagwise.exe instalado (não pelo código-fonte)."""
    return getattr(sys, "frozen", False)


def parse(v: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", v or "")[:4]) or (0,)


def check(force: bool = False) -> dict:
    """{"current", "latest", "newer", "notes", "url", "page"} — consulta no máximo 1 vez por hora."""
    if not force and _cache.get("at", 0) > time.time() - 3600:
        return _cache["info"]
    info = {"current": __version__, "latest": None, "newer": False, "notes": "", "url": None, "page": None}
    try:
        r = httpx.get(f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest", timeout=8,
                      headers={"Accept": "application/vnd.github+json", "User-Agent": f"Tagwise/{__version__}"})
        if r.status_code == 200:
            d = r.json()
            exe = next((a["browser_download_url"] for a in d.get("assets", [])
                        if a["name"].lower().endswith(".exe")), None)
            info.update(latest=d.get("tag_name", "").lstrip("v"), notes=(d.get("body") or "")[:1500],
                        url=exe, page=d.get("html_url"))
            info["newer"] = bool(exe) and parse(info["latest"]) > parse(__version__)
        else:
            info["error"] = f"GitHub respondeu {r.status_code}"
    except Exception as e:
        info["error"] = type(e).__name__
    _cache.update(at=time.time(), info=info)
    return info


def download_and_run(url: str) -> Path:
    """Baixa o instalador e o executa em modo silencioso; o app deve fechar logo depois."""
    dest = Path(tempfile.gettempdir()) / "Tagwise-Setup.exe"
    with httpx.stream("GET", url, follow_redirects=True, timeout=60,
                      headers={"User-Agent": f"Tagwise/{__version__}"}) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_bytes(1 << 16):
                f.write(chunk)
    # /SILENT mostra só a barra de progresso; o instalador fecha o app e o abre de novo no fim
    subprocess.Popen([str(dest), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
                     close_fds=True)
    return dest
