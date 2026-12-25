"""v1.2.0.1: limpar e buscar de novo (identifica do zero, sem mexer no arquivo)."""
import json
import os

import pytest
from fastapi.testclient import TestClient

from mlo import analyze, db, online
from mlo.web import create_app
from tests.conftest import make_wav


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(online, "reachable", lambda: True)
    p = make_wav(tmp_path / "m" / "Ana Silva - Canção Certa.wav", 2,
                 {"artist": "Zed", "title": "Errado", "album": "Disco Velho", "date": "1999", "genre": "Rock"})
    with TestClient(create_app(tmp_path / "data")) as c:
        c.r, c.p = c.app.state.runner, p
        c.sc = c.r.start_scan([tmp_path / "m"])
        c.r.wait(c.sc, 20)
        c.db = db.connect(tmp_path / "data" / "library.db")
        c.fid = c.db.execute("SELECT id FROM files").fetchone()[0]
        yield c
        c.db.close()


def _prop(c):
    return dict(c.db.execute("SELECT * FROM proposals WHERE file_id=?", (c.fid,)).fetchone())


def test_fresh_ignores_tags(app):
    assert _prop(app)["artist"] == "Zed"  # sem "fresh" as tags mandam
    app.db.execute("UPDATE files SET fresh=1"); app.db.commit()
    analyze.analyze_job(app.db, app.sc)
    app.db.commit()
    p = _prop(app)
    assert (p["artist"], p["title"]) == ("Ana Silva", "Canção Certa"), p
    assert p["album"] != "Disco Velho"


def _fresh(app, monkeypatch, finder):
    monkeypatch.setattr(online, "find_match", finder)
    app.db.execute("UPDATE proposals SET edited=1, cover='x', lyrics='[00:01]a' WHERE file_id=?", (app.fid,))
    app.db.commit()
    r = app.post(f"/review/{app.sc}/fresh", data={"ids": [app.fid]}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/jobs/")
    jid = int(r.headers["location"].split("/")[-1])
    app.r.wait(jid, 30)
    return app.r.get(jid)


def test_fresh_notfound_keeps_tags(app, monkeypatch):
    j = _fresh(app, monkeypatch, lambda p, d, fast=False: None)
    assert j["status"] == "completed"
    p = _prop(app)
    assert p["confidence"] == 60 and p["edited"] == 0 and p["cover"] is None and p["lyrics"] is None
    assert "Não encontrada do zero: mantidas as tags do arquivo" in json.loads(p["issues"])
    tags = dict(app.db.execute("SELECT * FROM tags_original WHERE file_id=?", (app.fid,)).fetchone())
    for k in ("artist", "title", "album", "date", "genre"):
        assert p[k], k  # nenhum campo que existia na tag fica vazio
    assert (p["artist"], p["title"]) == ("Ana Silva", "Canção Certa")  # o que o nome já dizia vale
    assert p["album"] == tags["album"] and p["genre"] == "Rock" and p["date"] == "1999"
    assert app.db.execute("SELECT fresh FROM files").fetchone()[0] == 0


def test_fresh_found_online_wins(app, monkeypatch):
    j = _fresh(app, monkeypatch, lambda p, d, fast=False: (
        "deezer", {"artist": "Ana Silva", "title": "Canção Certa", "album": "Disco Novo", "date": "2020"}, []))
    p = _prop(app)
    assert p["source"] == "deezer" and p["album"] == "Disco Novo" and p["confidence"] != 60
    assert app.db.execute("SELECT fresh FROM files").fetchone()[0] == 0


def test_fresh_does_not_touch_file(app, monkeypatch):
    before = (app.p.stat().st_mtime, app.p.read_bytes())
    _fresh(app, monkeypatch, lambda p, d, fast=False: None)
    assert (app.p.stat().st_mtime, app.p.read_bytes()) == before


def test_recover_interrupted_finishes_fresh_search(app):
    """Servidor reiniciou no meio de "limpar e buscar de novo": nada fica em branco nem com fresh=1."""
    app.db.execute("UPDATE files SET fresh=1"); app.db.commit()
    analyze.analyze_job(app.db, app.sc); app.db.commit()
    assert _prop(app)["artist"] != "Zed" and _prop(app)["album"] != "Disco Velho"
    jid = app.r._create("identify", [], {"scan_job": app.sc, "scope": "ids", "fast": False, "ids": [app.fid]})
    app.db.execute("UPDATE jobs SET status='running' WHERE id=?", (jid,)); app.db.commit()
    assert app.r.recover_interrupted() >= 1
    assert app.r.get(jid)["status"] == "interrupted"
    assert app.db.execute("SELECT fresh FROM files").fetchone()[0] == 0
    p = _prop(app)
    assert p["album"] == "Disco Velho" and p["genre"] == "Rock"  # voltou a ter as tags do arquivo


def test_live_panel_error_never_skips_db_save(app, monkeypatch):
    from mlo import jobs
    def boom(*a, **k):
        raise RuntimeError("painel quebrou")
    monkeypatch.setattr(jobs.LIVE, "step", boom)
    _fresh(app, monkeypatch, lambda p, d, fast=False: (
        "deezer", {"artist": "Ana Silva", "title": "Canção Certa", "album": "Disco Novo", "date": "2020"}, []))
    assert _prop(app)["album"] == "Disco Novo"
