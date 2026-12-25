"""Instalar como app (PWA): manifest, service worker mínimo e ícones."""
import pytest
from fastapi.testclient import TestClient

from mlo import auth
from mlo.web import create_app


@pytest.fixture
def server(monkeypatch, tmp_path):
    monkeypatch.setenv("TAGWISE_SERVER", "1")
    monkeypatch.setenv("TAGWISE_ROOTS", str(tmp_path))
    monkeypatch.setenv("TAGWISE_PASSWORD", "s3nha")
    monkeypatch.delenv("TAGWISE_HOSTS", raising=False)
    auth.FAILS.clear()
    auth.BLOCKED.clear()
    return TestClient(create_app(tmp_path / "data"), client=("8.8.8.8", 5000))


def test_manifest_open_without_login(server):
    r = server.get("/manifest.webmanifest")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    m = r.json()
    assert (m["name"], m["short_name"], m["start_url"], m["display"]) == ("Tagwise", "Tagwise", "/", "standalone")
    assert m["background_color"] == "#060908" and m["theme_color"] == "#121816"
    sizes = {i["sizes"]: i for i in m["icons"]}
    assert set(sizes) == {"192x192", "512x512"}
    for i in m["icons"]:
        assert i["purpose"] == "any maskable" and i["type"] == "image/png"
        assert server.get(i["src"]).status_code == 200


def test_service_worker_scope_and_open(server):
    r = server.get("/sw.js")
    assert r.status_code == 200 and r.headers["service-worker-allowed"] == "/"
    assert "javascript" in r.headers["content-type"]
    assert "fetch" not in r.text and "caches" not in r.text  # sem interceptar nada (Range de áudio) nem cache


def test_icons_are_png_of_right_size():
    from pathlib import Path
    import struct
    for n in (192, 512):
        b = (Path(__file__).parent.parent / "mlo" / "static" / f"icon-{n}.png").read_bytes()
        assert b[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", b[16:24]) == (n, n)


def test_pages_link_manifest_and_register_sw_only_on_server(server, monkeypatch, tmp_path):
    with server as c:
        c.post("/login", data={"user": "admin", "password": "s3nha"})
        t = c.get("/").text
    assert 'rel="manifest"' in t and 'name="theme-color"' in t and "apple-touch-icon" in t
    assert "window.TAGWISE_SERVER = true" in t and "data-install" in t
    monkeypatch.delenv("TAGWISE_SERVER")
    with TestClient(create_app(tmp_path / "d2")) as c:
        assert "window.TAGWISE_SERVER = false" in c.get("/").text
