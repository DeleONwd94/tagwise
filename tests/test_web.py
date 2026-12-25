import time

import pytest
from fastapi.testclient import TestClient

from mlo.web import create_app
from tests.conftest import make_wav


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "data")) as c:
        yield c


def test_home_ok(client):
    r = client.get("/")
    assert r.status_code == 200 and "Pasta principal" in r.text and "Pastas de origem" not in r.text  # primeiro uso
    assert "Pastas de origem" in client.post("/quick-setup", data={"skip": "1"}).text


def test_scan_invalid_folder(client, tmp_path):
    r = client.post("/scan", data={"roots": str(tmp_path / "nao_existe")})
    assert r.status_code == 400 and "Pasta não encontrada" in r.text
    assert client.app.state.runner.list_jobs() == []


def test_scan_flow(client, tmp_path):
    for i in range(2):
        make_wav(tmp_path / "Músicas" / f"{i}.wav", tags={"artist": "Zé Vaqueiro"})
    r = client.post("/scan", data={"roots": str(tmp_path / "Músicas")}, follow_redirects=False)
    assert r.status_code == 303
    job_id = int(r.headers["location"].rsplit("/", 1)[1])
    client.app.state.runner.wait(job_id, 10)
    s = client.get(f"/jobs/{job_id}/status").text
    assert "Concluído" in s and "2/2" in s
    assert "Zé Vaqueiro" in client.get(f"/files?job={job_id}").text


def test_online_compare_and_apply(client, tmp_path, monkeypatch):
    from mlo import online
    make_wav(tmp_path / "M" / "a.wav", seconds=2, tags={"artist": "Ana", "title": "Canção"})
    r = client.post("/scan", data={"roots": str(tmp_path / "M")}, follow_redirects=False)
    job_id = int(r.headers["location"].rsplit("/", 1)[1])
    client.app.state.runner.wait(job_id, 10)
    fid = client.app.state.runner._conn().execute("SELECT id FROM files").fetchone()[0]
    fake = {"source": "itunes", "id": "9", "title": "Canção", "artist": "Ana", "album": "Disco X",
            "albumartist": "Ana", "date": "2020", "tracknumber": "3", "discnumber": "1", "genre": "MPB",
            "cover": None, "duration": 14, "preview": "http://x/p.m4a", "link": None}
    monkeypatch.setattr(online, "SEARCHERS", {"itunes": lambda q: [dict(fake)]})
    html = client.get(f"/files/{fid}/online").text
    assert "Seu arquivo" in html and "Disco X" in html and "vai preencher" in html
    assert "+12 s mais longa" in html and "12 s de diferença" in html
    seen = []
    monkeypatch.setattr(online, "SEARCHERS", {"itunes": lambda q: seen.append(q) or [dict(fake)]})
    client.get(f"/files/{fid}/online", params={"artist": "Bia", "title": "Outra"})
    assert seen == ["Bia Outra"]  # campos editados (não salvos) mudam a busca
    monkeypatch.setattr(online, "details", lambda s, i: {k: fake.get(k) for k in online.DETAIL_KEYS})
    row = client.post(f"/files/{fid}/online/itunes/9", data={"agree": "deezer"}).text
    assert "Disco X" in row and "iTunes" in row and "2 fontes" in row
    assert client.get(f"/files/{fid}/audio").status_code == 200
