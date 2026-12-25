"""1.2.0.3: motivo da falha no painel ao vivo e aviso de fonte desligada nas Configurações."""
import pytest
from fastapi.testclient import TestClient

from mlo import db, jobs, online
from mlo.jobs import JobRunner
from mlo.live import Live
from mlo.web import create_app
from tests.conftest import make_wav


def test_live_chip_shows_reason(tmp_path, monkeypatch):
    from mlo import fingerprint
    monkeypatch.setattr(fingerprint, "fpcalc_path", lambda: None)
    L = Live(); monkeypatch.setattr(jobs, "LIVE", L)
    p = tmp_path / "j.db"
    c = db.connect(p); db.migrate(c); c.close()
    runner = JobRunner(p)
    make_wav(tmp_path / "m" / "a.wav", tags={"artist": "A", "title": "T"})
    j = runner.start_scan([tmp_path / "m"]); runner.wait(j, 10)

    def fail(prop, dur, fast=False):
        raise online.SearchError("sem resposta de Deezer")

    monkeypatch.setattr(online, "find_match", fail)
    monkeypatch.setattr(online, "reachable", lambda: True)
    i = runner.start_identify(j, scope="missing"); runner.wait(i, 20)
    stages = {s["stage"]: s for s in L.snapshot(j)[0]["stages"]}
    assert stages["online"]["text"] == "falhou: sem resposta de Deezer"


def test_live_reason_is_short(tmp_path, monkeypatch):
    assert jobs._reason("SearchError: " + "x" * 200) == "x" * 80
    assert jobs._reason("HTTPStatusError: erro 503") == "erro 503"


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "data")) as c:
        yield c


def test_settings_shows_disabled_source(client):
    online.DISABLED["lastfm"] = "Pro Required - subscription"
    try:
        r = client.get("/settings")
    finally:
        online.DISABLED.clear()
    assert r.status_code == 200
    assert "Last.fm desligada" in r.text and "Pro Required" in r.text


def test_settings_no_warning_when_all_ok(client):
    online.DISABLED.clear()
    assert "desligada" not in client.get("/settings").text
