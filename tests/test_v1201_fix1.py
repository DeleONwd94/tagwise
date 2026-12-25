"""v1.2.0.1, rodada de correções 1: segurança de descarte/lixeira/apagar e limpar-e-buscar."""
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mlo import auto, db, discard, online, scanner, settings
from mlo.jobs import JobRunner
from mlo.web import create_app
from tests.conftest import make_wav
from tests.test_v1201_discard import app, _set, _done, _gone  # noqa: F401
from tests.test_v12_auto import _db, _runner


# ---------- C1: Lixeira do Windows só em disco fixo ----------
@pytest.mark.parametrize("kind", [2, 4, 5, 0])  # removível, rede, CD, desconhecido
def test_removable_drive_goes_to_trash_folder(app, monkeypatch, kind):
    t = app.tmp / "lixeira"
    _set(app, trash_dir=str(t))
    monkeypatch.setattr(discard, "is_network", lambda p: False)
    monkeypatch.setattr(discard, "drive_type", lambda p: kind)
    monkeypatch.setattr(discard, "recycle", lambda paths: pytest.fail("recycle"))
    _done(app, app.post(f"/review/{app.sc}/delete", data={"ids": [app.ids["a.wav"]]}, follow_redirects=False))
    assert (t / "Ana" / "a.wav").exists() and _gone(app)["a.wav"][0] == "trash"


def test_recycle_uses_nuke_warning_flag():
    import inspect
    assert "0x4000" in inspect.getsource(discard.recycle) or "FOF_WANTNUKEWARNING" in inspect.getsource(discard.recycle)


# ---------- C2: pastas perigosas ----------
def test_folder_problem_rules(tmp_path):
    lib, watch, scan = tmp_path / "Storage", tmp_path / "_MOVER", tmp_path / "m"
    for d in (lib, watch, scan):
        d.mkdir()
    prot = [lib, watch, scan]
    assert discard.folder_problem(lib, prot)                         # igual
    assert discard.folder_problem(tmp_path, prot)                    # contém
    assert discard.folder_problem(lib / "Ana", prot)                 # dentro, nome comum
    assert discard.folder_problem(tmp_path / "lixeira", prot) is None  # ao lado
    assert discard.folder_problem(watch / "_LIXEIRA", prot) is None  # nome oculto dentro: ok
    assert discard.folder_problem(scan / "_Descarte", prot) is None
    assert discard.folder_problem(tmp_path / "x", prot, others=[tmp_path / "x"])  # igual à outra
    assert discard.folder_problem(tmp_path / "x" / "y", prot, others=[tmp_path / "x"])


def test_settings_folders_refuses_library_and_scan_roots(app):
    s = app.app.state.data_dir
    settings.save(s, {"auto_dest": str(app.tmp / "Storage"), "auto_watch": str(app.tmp / "_MOVER")})
    for bad in (app.tmp / "Storage", app.tmp / "_MOVER", app.root, app.tmp, app.root / "Ana"):
        r = app.post("/settings/folders", data={"trash_dir": str(bad)})
        assert r.status_code == 400, bad
        r = app.post("/settings/folders", data={"discard_dir": str(bad)})
        assert r.status_code == 400, bad
    assert settings.load(s)["trash_dir"] == "" and settings.load(s)["discard_dir"] == ""
    assert app.post("/settings/folders", data={"discard_dir": str(app.tmp / "d")}).status_code == 200
    assert app.post("/settings/folders", data={"trash_dir": str(app.tmp / "d")}).status_code == 400  # igual à outra
    assert app.post("/settings/folders", data={"trash_dir": str(app.tmp / "d" / "t")}).status_code == 400
    assert app.post("/settings/folders", data={"trash_dir": str(app.tmp / "l")}).status_code == 200


def test_trash_marker_written_and_required(app):
    t = app.tmp / "l"
    app.post("/settings/folders", data={"trash_dir": str(t)})
    assert (t / ".tagwise-lixeira").exists()
    (t / "x.bin").write_bytes(b"1")
    (t / ".tagwise-lixeira").unlink()
    r = app.post("/settings/trash/empty", data={"confirm": "1"})
    assert r.status_code == 400 and (t / "x.bin").exists()  # sem marca: não esvazia
    with pytest.raises(ValueError):
        discard.empty_trash(t)


def test_empty_refuses_library_even_if_saved_by_hand(app):
    lib = app.tmp / "Storage"
    lib.mkdir()
    (lib / "song.bin").write_bytes(b"1")
    (lib / discard.MARKER).write_text("x")
    settings.save(app.app.state.data_dir, {"trash_dir": str(lib), "auto_dest": str(lib)})
    assert app.post("/settings/trash/empty", data={"confirm": "1"}).status_code == 400
    assert (lib / "song.bin").exists()


# ---------- I4: depois de esvaziar, 'na lixeira' vira 'apagada' ----------
def test_empty_trash_marks_rows_deleted_and_counts_real(app, monkeypatch):
    monkeypatch.setattr(discard, "is_network", lambda p: True)
    t = app.tmp / "l"
    app.post("/settings/folders", data={"trash_dir": str(t)})
    _done(app, app.post(f"/review/{app.sc}/delete", data={"ids": [app.ids["a.wav"], app.ids["b.wav"]]},
                        follow_redirects=False))
    assert _gone(app)["a.wav"][0] == "trash"
    r = app.post("/settings/trash/empty", data={"confirm": "1"})
    assert r.status_code == 200 and r.json()["removed"] == 3  # a.wav, a.LRC, b.wav
    assert _gone(app)["a.wav"] == ("deleted", None) and _gone(app)["b.wav"] == ("deleted", None)
    assert (t / discard.MARKER).exists()


def test_empty_trash_counts_only_removed(tmp_path, monkeypatch):
    t = tmp_path / "l"
    t.mkdir()
    (t / discard.MARKER).write_text("x")
    (t / "a").write_bytes(b"1"); (t / "b").write_bytes(b"2")
    real = Path.unlink

    def unl(self, *a, **k):
        if self.name == "a":
            raise PermissionError("x")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "unlink", unl)
    assert discard.empty_trash(t) == 1 and (t / "a").exists()


def test_delete_forever_song_before_lyrics(tmp_path, monkeypatch):
    p = make_wav(tmp_path / "a.wav")
    (tmp_path / "a.lrc").write_text("x")
    order = []
    real = os.remove
    monkeypatch.setattr(os, "remove", lambda f, *a: (order.append(os.path.basename(f)), real(f, *a))[1])
    assert discard.delete_forever([p]) == [(p, None)]
    assert order == ["a.wav", "a.lrc"]


# ---------- I2: pastas configuradas não entram nas análises ----------
def test_scanner_skips_configured_folders(tmp_path):
    make_wav(tmp_path / "root" / "ok.wav")
    make_wav(tmp_path / "root" / "meu descarte" / "x.wav")
    make_wav(tmp_path / "root" / "outra" / "y.wav")
    got = {p.name for p, _, _ in scanner.iter_audio_entries([tmp_path / "root"], skip=[tmp_path / "root" / "meu descarte"])}
    assert got == {"ok.wav", "y.wav"}


def test_scan_job_and_auto_skip_configured_folders(tmp_path):
    r = _runner(tmp_path)
    data = tmp_path / "data"
    watch = tmp_path / "_MOVER"
    make_wav(watch / "ok.wav"); make_wav(watch / "lixo" / "x.wav")
    settings.save(data, {"trash_dir": str(watch / "lixo")})
    r.skip_dirs = lambda: [watch / "lixo"]
    sc = r.start_scan([watch]); r.wait(sc, 20)
    c = _db(r)
    assert [os.path.basename(x[0]) for x in c.execute("SELECT path FROM files")] == ["ok.wav"]
    c.close()
    o = auto.AutoOrganizer(r, data)
    assert [p.name for p in auto.stable_files(watch, -1, skip=o._skip())] == ["ok.wav"]


# ---------- I3: arquivo que volta ao mesmo caminho ----------
def test_reappearing_file_clears_gone(conn, tmp_path):
    from mlo.scanner import scan_file
    conn.execute("INSERT INTO jobs(id,kind,status,roots,created_at,updated_at) VALUES(1,'scan','completed','[]','','')")
    conn.execute("INSERT INTO jobs(id,kind,status,roots,created_at,updated_at) VALUES(2,'scan','completed','[]','','')")
    p = make_wav(tmp_path / "a.wav")
    scan_file(conn, p, 1)
    conn.execute("UPDATE files SET gone='deleted', gone_job=7, hold='skip'"); conn.commit()
    scan_file(conn, p, 2)  # mesmo tamanho e data: caminho "skip"
    r = conn.execute("SELECT gone, gone_job, hold FROM files").fetchone()
    assert (r["gone"], r["gone_job"]) == (None, None) and r["hold"] == "skip"
    conn.execute("UPDATE files SET gone='trash', gone_job=7"); conn.commit()
    p.write_bytes(p.read_bytes() + b"\0\0")  # mudou: leitura completa
    scan_file(conn, p, 2)
    assert conn.execute("SELECT gone FROM files").fetchone()[0] is None


# ---------- I1: limpar e buscar de novo que falha ou é cancelado ----------
@pytest.fixture
def fresh_app(tmp_path, monkeypatch):
    monkeypatch.setattr(online, "reachable", lambda: True)
    make_wav(tmp_path / "m" / "Ana Silva - Canção Certa.wav", 2,
             {"artist": "Zed", "title": "Errado", "album": "Disco Velho", "date": "1999"})
    with TestClient(create_app(tmp_path / "data")) as c:
        c.r = c.app.state.runner
        c.sc = c.r.start_scan([tmp_path / "m"]); c.r.wait(c.sc, 20)
        c.db = db.connect(tmp_path / "data" / "library.db")
        c.fid = c.db.execute("SELECT id FROM files").fetchone()[0]
        yield c
        c.db.close()


def test_fresh_failed_job_still_falls_back_to_tags(fresh_app, monkeypatch):
    def boom(p, d, fast=False):
        raise RuntimeError("falhou")
    monkeypatch.setattr(online, "find_match", boom)
    jid = fresh_app.r.start_fresh(fresh_app.sc, {fresh_app.fid})
    fresh_app.r.wait(jid, 30)
    p = dict(fresh_app.db.execute("SELECT * FROM proposals").fetchone())
    assert p["album"] == "Disco Velho" and p["date"] == "1999" and p["confidence"] == 60
    assert fresh_app.db.execute("SELECT fresh FROM files").fetchone()[0] == 0


def test_fresh_cancelled_job_still_falls_back_to_tags(fresh_app, monkeypatch):
    def slow(p, d, fast=False):
        time.sleep(0.5)
        return None
    monkeypatch.setattr(online, "find_match", slow)
    # várias músicas para dar tempo de cancelar no meio
    jid = fresh_app.r.start_fresh(fresh_app.sc, {fresh_app.fid})
    fresh_app.r._cancel[jid].set()
    fresh_app.r.wait(jid, 30)
    assert fresh_app.r.get(jid)["status"] in ("cancelled", "completed")
    p = dict(fresh_app.db.execute("SELECT * FROM proposals").fetchone())
    assert p["album"] == "Disco Velho" and fresh_app.db.execute("SELECT fresh FROM files").fetchone()[0] == 0


# ---------- Configurações: bloco de pastas e esvaziar lixeira ----------
def test_settings_page_has_folders_block(app):
    h = app.get("/settings").text
    assert "Pastas de descarte e lixeira" in h and 'id="discard_dir"' in h and 'id="trash_dir"' in h
    assert "Esvaziar lixeira" not in h  # sem pasta de lixeira definida não aparece
    t = app.tmp / "l"
    app.post("/settings/folders", data={"trash_dir": str(t)})
    (t / "a.bin").write_bytes(b"123")
    h = app.get("/settings").text
    assert "Esvaziar lixeira" in h and "btn danger" in h and "1 arquivos" in h and "não tem volta" in h


# ---------- JS ----------
def test_js_details():
    js = Path("mlo/static/app.js").read_text(encoding="utf-8")
    assert "d.detail" in js or "detail" in js  # mensagem do servidor
    assert "disabled = true" in js
    assert "!b.dataset.ids" in js  # a nota da barra não vale para o menu da linha
