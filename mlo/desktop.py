"""Abre o Tagwise numa janela própria (sem navegador).

O servidor local roda numa porta livre, em segundo plano; a janela usa o
motor do Edge (WebView2) que já vem no Windows 10/11. Fechar a janela fecha o app.
"""
import socket
import sys
import threading
import time

from mlo import __version__, config


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _quiet_console() -> None:
    """No .exe sem console, stdout/stderr não existem: manda tudo para um arquivo de log."""
    if sys.stdout is None or sys.stderr is None:
        log = open(config.data_dir() / "tagwise.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log


def main() -> None:
    _quiet_console()
    import uvicorn
    import webview
    from mlo.web import app

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None,
                                           log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(300):  # até 15 s para o servidor subir
        if server.started:
            break
        time.sleep(0.05)

    win = webview.create_window(f"Tagwise {__version__}", f"http://127.0.0.1:{port}/",
                                width=1320, height=900, min_size=(900, 600), background_color="#10201c")
    config.window = win
    webview.start()
    server.should_exit = True


if __name__ == "__main__":
    main()
