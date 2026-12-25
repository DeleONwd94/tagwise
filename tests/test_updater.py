from mlo import updater
from tests.test_web import client  # noqa: F401  (fixture)


class Resp:
    status_code = 200

    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


def fake_release(tag):
    return Resp({"tag_name": tag, "body": "Novidades", "html_url": "https://x/r",
                 "assets": [{"name": "Tagwise-Setup.exe", "browser_download_url": "https://x/s.exe"}]})


def test_parse_compara_versoes():
    assert updater.parse("v1.2.10") > updater.parse("1.2.9")
    assert updater.parse("1.0.0") == (1, 0, 0)


def test_check_detecta_versao_nova(monkeypatch):
    monkeypatch.setattr(updater, "__version__", "1.0.0")
    monkeypatch.setattr(updater.httpx, "get", lambda *a, **k: fake_release("v1.1.0"))
    info = updater.check(force=True)
    assert info["newer"] and info["latest"] == "1.1.0" and info["url"] == "https://x/s.exe"
    monkeypatch.setattr(updater.httpx, "get", lambda *a, **k: fake_release("v1.0.0"))
    assert not updater.check(force=True)["newer"]


def test_check_sem_internet_nao_quebra(monkeypatch):
    def boom(*a, **k):
        raise OSError("offline")
    monkeypatch.setattr(updater.httpx, "get", boom)
    info = updater.check(force=True)
    assert info["newer"] is False and info["error"] == "OSError"


def test_rota_update(client, monkeypatch):
    monkeypatch.setattr(updater.httpx, "get", lambda *a, **k: fake_release("v9.0.0"))
    d = client.get("/api/update?force=1").json()
    assert d["newer"] and d["can_install"] is False  # rodando pelo código-fonte
    assert client.post("/api/update/install").status_code == 400


def test_parse_four_parts():
    assert updater.parse("1.2.0.1") > updater.parse("1.2.0")
    assert updater.parse("v1.2.0.2") > updater.parse("1.2.0.1")
    assert updater.parse("1.2.0") == (1, 2, 0)
