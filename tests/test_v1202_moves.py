"""1.2.0.2: quadro “movendo agora” na tela da organização (por faixa, por pasta, problemas)."""
import json

import pytest
from fastapi.testclient import TestClient

from mlo import db
from mlo.web import create_app


@pytest.fixture
def app(tmp_path):
    with TestClient(create_app(tmp_path / "data")) as c:
        c.db = db.connect(tmp_path / "data" / "library.db")
        yield c
        c.db.close()


def _job(c, kind="organize", status="running", roots=("/dest",), params=None):
    with c.db:
        return c.db.execute(
            "INSERT INTO jobs(kind,status,roots,params,created_at,updated_at) VALUES(?,?,?,?,'x','x')",
            (kind, status, json.dumps(list(roots)), json.dumps(params or {"mode": "move"}))).lastrowid


def _op(c, job, src, dst, status="pending", error=None, file_id=1):
    with c.db:
        return c.db.execute("INSERT INTO operations(job_id,file_id,src,dst,mode,status,error) VALUES(?,?,?,?,'move',?,?)",
                            (job, file_id, src, dst, status, error)).lastrowid


def test_tracks_view_shows_moving_done_and_queue(app):
    j = _job(app)
    a = _op(app, j, "/in/x/um.mp3", "/dest/Ana/Disco/01 Um.mp3", "done")
    b = _op(app, j, "/in/x/dois.mp3", "/dest/Ana/Disco/02 Dois.mp3")
    _op(app, j, "/in/x/tres.mp3", "/dest/Ana/Outro/01 Tres.mp3")
    app.app.state.runner._moving[j] = {b: 1.0}
    r = app.get(f"/jobs/{j}/moves?view=tracks")
    assert r.status_code == 200
    t = r.text
    assert "01 Um.mp3" in t and "02 Dois.mp3" in t and "01 Tres.mp3" in t
    assert "Ana/Disco" in t.replace("\\", "/") and "/in/x" in t.replace("\\", "/")
    assert "✓ 1" in t and "⟳ 1" in t and "⏳ 1" in t
    assert "Movendo…" in t and "Próximas na fila" in t
    assert t.index("02 Dois.mp3") < t.index("01 Um.mp3")  # o que está movendo fica no topo
    assert a


def test_folders_view_groups_by_destination(app):
    j = _job(app)
    _op(app, j, "/in/1.mp3", "/dest/Ana/Disco/1.mp3", "done")
    _op(app, j, "/in/2.mp3", "/dest/Ana/Disco/2.mp3")
    _op(app, j, "/in/3.mp3", "/dest/Bia/Album/3.mp3", "done")
    r = app.get(f"/jobs/{j}/moves?view=folders")
    t = r.text.replace("\\", "/")
    assert "Ana/Disco" in t and "Bia/Album" in t
    assert "1 de 2" in t and "1 de 1" in t
    assert "parcial" in t and "concluída" in t


def test_errors_view_and_page_has_panel(app):
    j = _job(app, status="completed")
    _op(app, j, "/in/ruim.mp3", "/dest/A/B/ruim.mp3", "error", "PermissionError: negado")
    r = app.get(f"/jobs/{j}/moves?view=errors")
    assert "ruim.mp3" in r.text and "PermissionError" in r.text
    page = app.get(f"/jobs/{j}")
    assert "Movendo agora" in page.text and "Por pasta" in page.text and f"/jobs/{j}/moves" in page.text


def test_undo_job_reads_ops_of_original(app):
    j = _job(app, status="completed")
    _op(app, j, "/in/a.mp3", "/dest/A/a.mp3", "undone")
    _op(app, j, "/in/b.mp3", "/dest/A/b.mp3", "done")
    u = _job(app, kind="undo", roots=(), params={"of": j})
    r = app.get(f"/jobs/{u}/moves?view=tracks")
    assert r.status_code == 200
    assert "a.mp3" in r.text and "b.mp3" in r.text and "desfeitas" in r.text


def test_moves_404_for_other_kinds(app):
    j = _job(app, kind="scan", roots=())
    assert app.get(f"/jobs/{j}/moves").status_code == 404
