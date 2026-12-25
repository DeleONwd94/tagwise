"""v1.2.0.1: descartar, lixeira e apagar (com trazer de volta)."""
import json
import os

import pytest
from fastapi.testclient import TestClient

from mlo import db, discard, settings
from mlo.web import create_app
from tests.conftest import make_wav


@pytest.fixture
def app(tmp_path):
    root = tmp_path / "m"
    make_wav(root / "Ana" / "a.wav", tags={"artist": "Ana", "title": "A", "album": "D", "tracknumber": "1"})
    (root / "Ana" / "a.LRC").write_text("[00:01]oi", encoding="utf-8")
    make_wav(root / "Ana" / "b.wav", tags={"artist": "Ana", "title": "B", "album": "D", "tracknumber": "2"})
    with TestClient(create_app(tmp_path / "data")) as c:
        c.r, c.root, c.tmp = c.app.state.runner, root, tmp_path
        c.sc = c.r.start_scan([root])
        c.r.wait(c.sc, 20)
        c.db = db.connect(tmp_path / "data" / "library.db")
        c.ids = {os.path.basename(r["path"]): r["id"]
                 for r in c.db.execute("SELECT id, path FROM files ORDER BY path")}
        yield c
        c.db.close()


def _set(app, **kw):
    settings.save(app.app.state.data_dir, kw)


def _done(app, r):
    assert r.status_code == 303, r.text
    jid = int(r.headers["location"].rstrip("/").split("/")[-1])
    app.r.wait(jid, 20)
    return jid


def _gone(app):
    return {os.path.basename(r["path"]): (r["gone"], r["gone_job"]) for r in
            app.db.execute("SELECT path, gone, gone_job FROM files")}


def test_discard_without_folder_asks(app):
    r = app.post(f"/review/{app.sc}/discard", data={"ids": [app.ids["a.wav"]]}, follow_redirects=False)
    assert r.status_code == 409
    j = r.json()
    assert j["need"] == "discard_dir" and j["suggest"].replace("\\", "/").endswith("/m/_Descarte")
    assert (app.root / "Ana" / "a.wav").exists()


def test_discard_moves_with_lyrics_and_marks_gone(app):
    dd = app.tmp / "descarte"
    _set(app, discard_dir=str(dd))
    jid = _done(app, app.post(f"/review/{app.sc}/discard", data={"ids": [app.ids["a.wav"]]}, follow_redirects=False))
    assert (dd / "Ana" / "a.wav").exists() and (dd / "Ana" / "a.LRC").exists()
    assert not (app.root / "Ana" / "a.wav").exists() and (app.root / "Ana" / "b.wav").exists()
    g = _gone(app)
    assert g["a.wav"] == ("discard", jid) and g["b.wav"] == (None, None)
    assert app.get(f"/review?job={app.sc}&filter=discarded").status_code == 200


def test_restore_brings_back(app):
    dd = app.tmp / "descarte"
    _set(app, discard_dir=str(dd))
    _done(app, app.post(f"/review/{app.sc}/discard", data={"ids": [app.ids["a.wav"], app.ids["b.wav"]]},
                        follow_redirects=False))
    r = app.post(f"/review/{app.sc}/restore", data={"ids": [app.ids["a.wav"]]}, follow_redirects=False)
    assert r.status_code == 303
    for _ in range(100):
        if _gone(app)["a.wav"] == (None, None):
            break
        import time; time.sleep(0.1)
    assert (app.root / "Ana" / "a.wav").exists() and (app.root / "Ana" / "a.LRC").exists()
    g = _gone(app)
    assert g["a.wav"] == (None, None) and g["b.wav"][0] == "discard"
    assert (dd / "Ana" / "b.wav").exists() and not (dd / "Ana" / "a.wav").exists()  # só a escolhida voltou


def test_delete_network_uses_trash(app, monkeypatch):
    tr_ = app.tmp / "lixeira"
    _set(app, trash_dir=str(tr_))
    monkeypatch.setattr(discard, "is_network", lambda p: True)
    monkeypatch.setattr(discard, "recycle", lambda paths: pytest.fail("recycle"))
    monkeypatch.setattr(discard, "delete_forever", lambda paths: pytest.fail("delete_forever"))
    real = os.remove
    monkeypatch.setattr(os, "remove", lambda p, *a, **k: pytest.fail("os.remove"))
    _done(app, app.post(f"/review/{app.sc}/delete", data={"ids": [app.ids["a.wav"]]}, follow_redirects=False))
    monkeypatch.setattr(os, "remove", real)
    assert (tr_ / "Ana" / "a.wav").exists() and (tr_ / "Ana" / "a.LRC").exists()
    assert _gone(app)["a.wav"][0] == "trash"


def test_delete_without_trash_folder_asks(app, monkeypatch):
    monkeypatch.setattr(discard, "is_network", lambda p: True)
    r = app.post(f"/review/{app.sc}/delete", data={"ids": [app.ids["a.wav"]]}, follow_redirects=False)
    assert r.status_code == 409 and r.json()["need"] == "trash_dir"
    assert r.json()["suggest"].replace("\\", "/").endswith("/m/_LIXEIRA")


def test_delete_local_desktop_recycles(app, monkeypatch):
    monkeypatch.setattr(discard, "is_network", lambda p: False)
    monkeypatch.setattr(discard, "drive_type", lambda p: 3)
    calls = []

    def fake(paths):
        calls.append([os.path.basename(str(p)) for p in paths])
        for p in paths:
            os.remove(p)
        return [(p, None) for p in paths]
    monkeypatch.setattr(discard, "recycle", fake)
    r = app.post(f"/review/{app.sc}/delete", data={"ids": [app.ids["a.wav"]]}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/review")
    assert sorted(calls[0]) == ["a.LRC", "a.wav"]
    assert _gone(app)["a.wav"] == ("deleted", None)
    assert not (app.root / "Ana" / "a.wav").exists()


def test_delete_forever_removes(app, monkeypatch):
    monkeypatch.setattr(discard, "is_network", lambda p: True)  # "definitivo" apaga mesmo em rede
    r = app.post(f"/review/{app.sc}/delete", data={"ids": [app.ids["a.wav"]], "forever": "1"}, follow_redirects=False)
    assert r.status_code == 303
    assert not (app.root / "Ana" / "a.wav").exists() and not (app.root / "Ana" / "a.LRC").exists()
    assert (app.root / "Ana" / "b.wav").exists()
    assert _gone(app)["a.wav"] == ("deleted", None)


def test_empty_trash_refuses_root(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        discard.empty_trash(Path_(""))
    with pytest.raises(ValueError):
        discard.empty_trash(Path_(tmp_path.anchor))
    monkeypatch.setenv("TAGWISE_SERVER", "1")
    monkeypatch.setenv("TAGWISE_ROOTS", str(tmp_path / "musicas"))
    (tmp_path / "musicas" / "x").mkdir(parents=True)
    with pytest.raises(ValueError):
        discard.empty_trash(tmp_path / "musicas")  # igual a uma pasta permitida
    with pytest.raises(ValueError):
        discard.empty_trash(tmp_path)  # acima dela


def test_trash_usage_and_empty(app):
    t = app.tmp / "lixeira"
    (t / "x").mkdir(parents=True)
    (t / "x" / "a.bin").write_bytes(b"123")
    (t / "b.bin").write_bytes(b"45")
    assert app.post("/settings/folders", data={"trash_dir": str(t)}).status_code == 200
    assert discard.trash_usage(t) == (2, 5)
    assert app.get("/settings/trash").json() == {"files": 2, "bytes": 5, "dir": str(t)}
    assert app.post("/settings/trash/empty", data={}, follow_redirects=False).status_code == 400  # sem confirmação
    assert (t / "b.bin").exists()
    r = app.post("/settings/trash/empty", data={"confirm": "1"}, follow_redirects=False)
    assert r.status_code in (200, 303) and t.is_dir() and [x.name for x in t.iterdir()] == [discard.MARKER]


def test_settings_folders_saves_and_creates(app):
    d = app.tmp / "novo" / "d"
    r = app.post("/settings/folders", data={"discard_dir": str(d)}, follow_redirects=False)
    assert r.status_code in (200, 303) and d.is_dir()
    assert settings.load(app.app.state.data_dir)["discard_dir"] == str(d)


def Path_(s):
    from pathlib import Path
    return Path(s)


def test_delete_mixed_validates_trash_before_recycling(app, monkeypatch):
    """Seleção com local + rede e pasta da lixeira ruim: recusa antes de mandar qualquer coisa para a Lixeira."""
    _set(app, trash_dir=str(app.root / "Ana"))  # pasta com músicas da biblioteca: recusada
    monkeypatch.setattr(discard, "use_recycle", lambda p: p.name == "a.wav")
    monkeypatch.setattr(discard, "recycle", lambda paths: pytest.fail("recycle"))
    r = app.post(f"/review/{app.sc}/delete", data={"ids": [app.ids["a.wav"], app.ids["b.wav"]]},
                 follow_redirects=False)
    assert r.status_code == 400, r.text
    assert (app.root / "Ana" / "a.wav").exists() and _gone(app)["a.wav"][0] is None


def test_desktop_refuses_cross_origin_post(app):
    t = app.tmp / "lixeira"
    (t / "x").mkdir(parents=True)
    (t / "x" / "a.bin").write_bytes(b"123")
    assert app.post("/settings/folders", data={"trash_dir": str(t)}).status_code == 200
    r = app.post("/settings/trash/empty", data={"confirm": "1"}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403 and (t / "x" / "a.bin").exists()
    r = app.post("/settings/trash/empty", data={"confirm": "1"}, headers={"Origin": "http://testserver"})
    assert r.status_code == 200 and not (t / "x").exists()
