import pytest
from fastapi.testclient import TestClient

from mlo import db, live
from mlo.live import Live
from mlo.web import create_app


@pytest.fixture
def app(tmp_path, monkeypatch):
    L = Live()
    monkeypatch.setattr(live, "LIVE", L)
    import mlo.web as web
    monkeypatch.setattr(web, "LIVE", L, raising=False)
    with TestClient(create_app(tmp_path / "data")) as c:
        c.L = L
        c.db = db.connect(tmp_path / "data" / "library.db")
        with c.db:
            c.job = c.db.execute("INSERT INTO jobs(kind,status,roots,params,created_at,updated_at) "
                                 "VALUES('scan','running','[]','{}','x','x')").lastrowid
        yield c
        c.db.close()


def _add(c, n, title, album, total=10, artist="Ana"):
    with c.db:
        fid = c.db.execute("INSERT INTO files(job_id,path,size,mtime,ext) VALUES(?,?,?,?,?)",
                           (c.job, f"/m/{n}.mp3", 1, 1.0, ".mp3")).lastrowid
        c.db.execute("INSERT INTO proposals(file_id,title,artist,album,tracknumber,tracktotal,confidence) "
                     "VALUES(?,?,?,?,?,?,95)", (fid, title, artist, album, str(n), total))
    return fid


def test_list_shows_chips_and_verdict(app):
    fid = _add(app, 1, "Estrela", "Disco")
    L = app.L
    L.begin(app.job, fid, "1.mp3", "audio"); L.step(app.job, fid, "audio", "ok")
    L.step(app.job, fid, "sound", "ok", "som 98% compatível")
    L.begin(app.job, "/m/9.mp3", "9.mp3", "online")
    L.finish(app.job, fid)
    r = app.get(f"/jobs/{app.job}/live?view=list")
    assert r.status_code == 200
    assert "1.mp3" in r.text and "9.mp3" in r.text
    assert "som 98% compatível" in r.text and 'chip ok' in r.text and 'chip run' in r.text
    assert "Pronta" in r.text


def test_albums_groups_two_tracks(app):
    a = _add(app, 1, "Um", "Disco")
    b = _add(app, 2, "Dois", "Disco")
    _add(app, 3, "Solto", None)
    for f in (a, b):
        app.L.begin(app.job, f, f"{f}.mp3", "online"); app.L.finish(app.job, f)
    r = app.get(f"/jobs/{app.job}/live?view=albums")
    assert r.status_code == 200
    assert "2 de 10 faixas" in r.text and "Disco" in r.text
    assert "chegou agora" in r.text


def test_follow_up_job_uses_scan_id_and_page_has_card(app):
    with app.db:
        j = app.db.execute("INSERT INTO jobs(kind,status,roots,params,created_at,updated_at) "
                           "VALUES('lyrics','completed','[]',?,'x','x')", (f'{{"scan_job": {app.job}}}',)).lastrowid
    app.L.begin(app.job, 5, "x.mp3", "lyrics")
    assert "x.mp3" in app.get(f"/jobs/{j}/live").text
    assert "Processando agora" in app.get(f"/jobs/{j}").text


def test_albums_with_accented_capitals(app):
    a = _add(app, 1, "Um", "ÁGUA VIVA")
    b = _add(app, 2, "Dois", "ÁGUA VIVA")
    for f in (a, b):
        app.L.begin(app.job, f, f"{f}.mp3", "online"); app.L.finish(app.job, f)
    assert "2 de 10 faixas" in app.get(f"/jobs/{app.job}/live?view=albums").text


def test_path_key_and_id_key_merge_into_one_row(app):
    fid = _add(app, 1, "Um", "Disco")
    app.L.begin(app.job, "/m/1.mp3", "1.mp3", "tags"); app.L.settle(app.job, "/m/1.mp3", "tags", "ok"); app.L.finish(app.job, "/m/1.mp3")
    app.L.begin(app.job, fid, "1.mp3", "online"); app.L.settle(app.job, fid, "online", "ok"); app.L.finish(app.job, fid)
    t = app.get(f"/jobs/{app.job}/live?view=list").text
    assert t.count("<b>1.mp3</b>") == 1
    assert "tags lidas" in t and "busca feita" in t  # etapa pronta sem texto: rótulo de feito, não o verbo
    assert "lendo tags" not in t


def test_job_page_reprocesses_htmx_after_view_change(app):
    html = app.get(f"/jobs/{app.job}").text
    # htmx 1.9 lê o hx-get uma vez: ao trocar a visão é preciso reprocessar o elemento
    assert "htmx.process(body)" in html
    assert "setAttribute('hx-get'" in html


def test_job_page_has_own_scroll_and_zoom(app):
    page = app.get(f"/jobs/{app.job}").text
    assert 'class="live-scroll"' in page
    assert 'data-zoom="-1"' in page and 'data-zoom="1"' in page and 'id="live-zoom"' in page
