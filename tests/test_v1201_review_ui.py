"""v1.2.0.1: tela da revisão com as ações sobre as músicas."""
import re

import pytest
from fastapi.testclient import TestClient

from mlo import db
from mlo.web import create_app
from tests.conftest import make_wav


@pytest.fixture
def app(tmp_path):
    for n in "abc":
        make_wav(tmp_path / "m" / f"{n}.wav", tags={"artist": "Ana", "title": n.upper(), "album": "D", "tracknumber": "1"})
    with TestClient(create_app(tmp_path / "data")) as c:
        c.sc = c.app.state.runner.start_scan([tmp_path / "m"])
        c.app.state.runner.wait(c.sc, 20)
        c.db = db.connect(tmp_path / "data" / "library.db")
        c.ids = {r["path"].split("\\")[-1].split("/")[-1]: r["id"] for r in c.db.execute("SELECT id, path FROM files")}
        yield c
        c.db.close()


def _page(app, **q):
    qs = "".join(f"&{k}={v}" for k, v in q.items())
    r = app.get(f"/review?job={app.sc}{qs}")
    assert r.status_code == 200
    return r.text


def test_page_has_the_five_buttons_and_row_menu(app):
    h = _page(app)
    for label in ("Limpar e buscar de novo", "Marcar para revisar", "Não organizar", "Mover para descarte", "Apagar"):
        assert label in h, label
    for act in ("fresh", "hold", "discard", "delete"):
        assert f'data-act="{act}"' in h
    assert 'class="rowmenu"' in h and 'Apagar definitivo' in h
    for tab in ("Marcadas ⚑", "Não organizar", "Descartadas", "Lixeira"):
        assert tab in h
    assert "Para revisar" in h  # a aba antiga (com dúvida) continua


def test_skip_row_is_dim_with_undo(app):
    i = app.ids["a.wav"]
    app.db.execute("UPDATE files SET hold='skip' WHERE id=?", (i,)); app.db.commit()
    h = _page(app)
    row = re.search(rf'<tr id="row-{i}".*?</tr>', h, re.S).group(0)
    assert 'class="dim"' in row and "desfazer" in row and "Não organizar" in row
    other = re.search(rf'<tr id="row-{app.ids["b.wav"]}"[^>]*>', h).group(0)
    assert "dim" not in other


def test_flagged_warning_and_filters(app):
    assert "marcadas para revisar" not in _page(app)
    app.db.execute("UPDATE files SET hold='review', hold_note='falta ano' WHERE id=?", (app.ids["a.wav"],))
    app.db.commit()
    h = _page(app)
    assert "1 músicas marcadas para revisar" in h and "falta ano" in h
    assert "1 músicas marcadas para revisar" in app.get(f"/organize?job={app.sc}").text
    f = _page(app, filter="flagged")
    assert "a.wav" in f and "b.wav" not in f


def test_discarded_filter_lists_only_that_one(app):
    app.db.execute("UPDATE files SET gone='discard', gone_job=NULL WHERE id=?", (app.ids["c.wav"],))
    app.db.execute("UPDATE files SET gone='deleted' WHERE id=?", (app.ids["b.wav"],))
    app.db.commit()
    d = _page(app, filter="discarded")
    assert "c.wav" in d and "a.wav" not in d and "b.wav" not in d and "Trazer de volta" in d
    t = _page(app, filter="trashed")
    assert "b.wav" in t and "c.wav" not in t
    assert "Descartada" in _page(app) and "Apagada" in _page(app)
