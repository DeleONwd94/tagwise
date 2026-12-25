"""v1.1.1: pesquisa online refeita, reanálise que não perde nada, cronômetro e estimativas."""
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from mlo import albums, analyze, db, estimate, online
from mlo.scanner import scan_file
from mlo.web import create_app
from tests.test_v11 import _job, make_flac


def _tags(i, **k):
    return {"title": f"T{i}", "artist": "Ana", "album": "Disco", "tracknumber": str(i), "date": "2010", **k}


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(online, "reachable", lambda: True)
    for i in range(1, 5):
        make_flac(tmp_path / "m" / "Disco" / f"0{i} T{i}.flac", 1, _tags(i))
    with TestClient(create_app(tmp_path / "data")) as c:
        c.r = c.app.state.runner
        c.sc = c.r.start_scan([tmp_path / "m"])
        c.r.wait(c.sc, 20)
        c.db = db.connect(tmp_path / "data" / "library.db")
        yield c
        c.db.close()


def _search(c, **data):
    r = c.post(f"/review/{c.sc}/identify", data=data, follow_redirects=False)
    j = int(r.headers["location"].split("/")[-1])
    c.r.wait(j, 30)
    return c.r.get(j)


def test_search_again_all_and_edited_untouched(app, monkeypatch):
    seen = []
    monkeypatch.setattr(online, "find_match", lambda p, d, fast=False: seen.append((p["title"], fast)) or
                        ("deezer", {"album": "Disco", "date": "2014", "genre": "Pop"}, []))
    app.db.execute("UPDATE proposals SET edited=1 WHERE title='T4'"); app.db.commit()
    j = _search(app, scope="missing", fast="1")
    assert j["total"] == 3 and j["elapsed"] > 0 and "3 com diferenças" in j["message"]
    assert _search(app, scope="missing")["total"] == 0
    seen.clear()
    assert _search(app, scope="all")["total"] == 3  # refaz com todas
    assert {s[1] for s in seen} == {False}
    rows = app.db.execute("SELECT title, date, genre, issues, edited FROM proposals ORDER BY title").fetchall()
    assert all(r["date"] == "2010" for r in rows)  # não muda: só avisa
    assert json.loads(rows[0]["issues"]).count("Online diz: ano 2014") == 1 and rows[3]["genre"] is None
    h = app.get(f"/review?job={app.sc}&filter=diff").text
    assert "Online diz: ano 2014" in h and "Todas de novo (3)" in h


def test_failures_are_not_notfound_and_can_repeat(app, monkeypatch):
    def fm(p, d, fast=False):
        if p["title"] == "T1":
            raise online.SearchError("sem resposta de Deezer")
        return None
    monkeypatch.setattr(online, "find_match", fm)
    j = _search(app, scope="all")
    assert j["errors"] == 1 and "1 não puderam" in j["message"] and "3 não encontradas" in j["message"]
    assert "Repetir só as 1" in app.get(f"/jobs/{j['id']}").text
    monkeypatch.setattr(online, "find_match", lambda p, d, fast=False: ("deezer", {}, []))
    assert _search(app, scope="failed")["total"] == 1


def test_no_internet_stops_and_resumes(app, monkeypatch):
    monkeypatch.setattr(online, "reachable", lambda: False)
    j = _search(app, scope="all")
    assert j["status"] == "failed" and "Sem conexão" in j["message"]
    monkeypatch.setattr(online, "reachable", lambda: True)
    monkeypatch.setattr(online, "find_match", lambda p, d, fast=False: None)
    app.r.resume_interrupted(j["id"])
    app.r.wait(j["id"], 20)
    assert app.r.get(j["id"])["status"] == "completed"
    app.r._launch(j["id"])  # retomar não repete o que esta tarefa já pesquisou
    app.r.wait(j["id"], 20)
    assert app.r.get(j["id"])["total"] == 0


def test_find_match_full_asks_everyone(monkeypatch):
    it = lambda s, **k: {"source": s, "id": "1", "title": "T", "artist": "Ana", "duration": 10, **k}
    calls = []

    def src(name, res):
        def f(q, n=5):
            calls.append(name)
            if isinstance(res, Exception):
                raise res
            return res
        return f
    monkeypatch.setattr(online, "active_sources", lambda: ["deezer", "itunes", "musicbrainz"])
    monkeypatch.setattr(online, "best_match", lambda p, d: calls.append("deezer") or it("deezer"))
    monkeypatch.setattr(online, "track_details", lambda i: {"title": "T", "album": "D", "genre": None})
    monkeypatch.setitem(online.SEARCHERS, "itunes", src("itunes", [it("itunes", genre="Pop", album="Outro", date="1999")]))
    monkeypatch.setitem(online.SEARCHERS, "musicbrainz", src("musicbrainz", httpx.ConnectError("x")))
    monkeypatch.setattr(online, "_sleep", lambda s: None)
    p = {"title": "T", "artist": "Ana"}
    s, d, agree = online.find_match(p, 10)
    assert (s, agree, d["genre"], d.get("date")) == ("deezer", ["itunes"], "Pop", None)
    assert calls == ["deezer", "itunes", "musicbrainz", "musicbrainz", "musicbrainz"]  # a que cai é tentada 3 vezes
    calls.clear()
    online.find_match(p, 10, fast=True)
    assert calls == ["deezer"]
    monkeypatch.setattr(online, "best_match", lambda p, d: None)
    monkeypatch.setitem(online.SEARCHERS, "itunes", src("itunes", []))
    # 1.2.0.3: Deezer e iTunes responderam "não tenho" e só o MusicBrainz caiu → não encontrada, não falha
    assert online.find_match(p, 10) is None
    monkeypatch.setitem(online.SEARCHERS, "itunes", src("itunes", httpx.ConnectError("x")))
    monkeypatch.setattr(online, "best_match", lambda p, d: (_ for _ in ()).throw(httpx.ConnectError("x")))
    with pytest.raises(online.SearchError):  # ninguém respondeu: aí sim é falha
        online.find_match(p, 10)


def test_pick_prefers_same_album_and_differences():
    c = [{"title": "T", "artist": "Ana", "album": "Coletânea", "duration": 10},
         {"title": "T", "artist": "Ana", "album": "Disco (Deluxe)", "duration": 11}]
    assert online._pick(c, {"title": "T", "artist": "Ana", "album": "Disco"}, 10) is c[1]
    assert online._pick(c, {"title": "T", "artist": "Ana", "album": "Nada"}, 10) is c[0]
    row = {"album": "Disco", "date": "2010", "tracknumber": "3"}
    assert online.differences(row, {"album": "Disco (Deluxe)", "date": "2010", "tracknumber": "9"}) is None
    assert online.differences(row, {"album": "Disco", "date": "2011", "tracknumber": "4"}) == "Online diz: ano 2011, faixa 4"
    o = {"album": "Outro", "date": "1999"}
    assert online.differences(row, {**o, "albums": ["Outro"]}) is None  # uma fonte só: pode ser coletânea
    assert online.differences(row, {**o, "albums": ["Outro", "Outro", "Disco"]}) is None
    assert online.differences(row, {**o, "albums": ["Outro", "Outro (Deluxe)"]}) == "Online diz: álbum “Outro”"
    assert not online.same_album("=", "÷")


def test_other_album_data_is_not_used(app, monkeypatch):
    monkeypatch.setattr(online, "find_match", lambda p, d, fast=False: (
        "deezer", {"album": "Coletânea", "label": "L", "barcode": "9", "genre": "Pop"}, []))
    app.db.execute("UPDATE proposals SET label='errada', source='deezer'"); app.db.commit()  # de uma pesquisa antiga
    _search(app, scope="all")
    r = app.db.execute("SELECT DISTINCT label, barcode, genre FROM proposals").fetchall()
    assert [tuple(x) for x in r] == [(None, None, "Pop")]


def test_deezer_quota_waits(monkeypatch):
    seq = [{"error": {"code": 4}}, {"data": [1]}]

    class R:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return seq.pop(0)
    rate = online.Rate(1000)
    monkeypatch.setattr(rate, "pause", lambda s: None)
    monkeypatch.setattr(online, "DEEZER_RATE", rate)
    monkeypatch.setattr(online, "client", lambda: type("C", (), {"get": lambda s, *a, **k: R()})())
    assert online.deezer_get("search") == {"data": [1]}


def test_reanalyze_keeps_albums_and_notes(conn, tmp_path):
    for i in (1, 2):
        scan_file(conn, make_flac(tmp_path / "Disco" / f"0{i} T{i}.flac", 1, _tags(i)), None)
    _job(conn)
    for akey, local in albums.groups(conn, 1).items():
        tracks = [{"title": f"T{i}", "duration": 1, "tracknumber": i + 5, "discnumber": 1} for i in (1, 2)]
        albums.apply(conn, 1, akey, local, {"album": {"source": "deezer", "id": "1", "title": "Disco (Deluxe)",
                                                    "artist": "Ana", "date": "2014"}, "tracks": tracks,
                                          "matches": albums.match_tracks(local, tracks)})
    conn.execute("UPDATE proposals SET issues=json_insert(issues,'$[#]','Pelo som (AcoustID) parece: X')")
    conn.commit()
    look = lambda: [tuple(r) for r in conn.execute("SELECT album,date,tracknumber,source,json(issues) FROM proposals")]
    before = look()
    assert before[0][:3] == ("Disco (Deluxe)", "2014", "6")
    analyze.analyze_job(conn, 1)
    analyze.analyze_job(conn, 1)
    assert look() == before


def test_changed_song_forgets_old_result(conn, tmp_path):
    p = make_flac(tmp_path / "d" / "01 X.flac", 1, _tags(1))
    scan_file(conn, p, None)
    _job(conn)
    online.apply_details(conn, 1, {"genre": "Rock", "cover": "http://x"}, only_missing=True)
    make_flac(p, 2, _tags(1, title="Outra"))
    scan_file(conn, p, 1)
    analyze.analyze_job(conn, 1)
    r = conn.execute("SELECT title, genre, source, cover FROM proposals").fetchone()
    assert tuple(r) == ("Outra", None, "local", None)


def test_revert_forgets_everything_typed(app):
    f = app.db.execute("SELECT file_id FROM proposals WHERE title='T1'").fetchone()[0]
    app.db.execute("UPDATE proposals SET source='deezer' WHERE file_id=?", (f,)); app.db.commit()
    app.post(f"/files/{f}", data={**_tags(1), "albumartist": "Ana", "discnumber": "", "genre": "ERRADO"})
    app.post(f"/files/{f}/revert")
    assert tuple(app.db.execute("SELECT genre, edited FROM proposals WHERE file_id=?", (f,)).fetchone()) == (None, 0)


def test_edits_count_for_duplicates(conn, tmp_path):
    for i in (1, 2):
        scan_file(conn, make_flac(tmp_path / "Disco" / f"0{i} T{i}.flac", 1, _tags(i)), None)
    _job(conn)
    conn.execute("UPDATE proposals SET edited=1, title='T1' WHERE file_id=2")
    conn.commit()
    analyze.analyze_job(conn, 1)
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE dup_of IS NOT NULL").fetchone()[0] == 1


def test_reanalyze_busy_and_count(app):
    r = app.post(f"/review/{app.sc}/reanalyze", follow_redirects=False)
    assert r.headers["location"].endswith("msg=0")
    app.db.execute("INSERT INTO jobs(kind,status,roots,params,created_at,updated_at) VALUES('albums','running','[]',?,'','')",
                   (json.dumps({"scan_job": app.sc}),))
    app.db.commit()
    r = app.post(f"/review/{app.sc}/reanalyze", follow_redirects=False)
    assert r.headers["location"].endswith("msg=busy") and "em andamento" in app.get(r.headers["location"]).text


def test_timer_does_not_count_pause():
    t = estimate.Timer(10)
    t.pause()
    a = t.elapsed()
    time.sleep(0.05)
    assert t.elapsed() == a >= 10
    t.resume()
    time.sleep(0.02)
    assert t.elapsed() > a


def test_estimates_learn_and_format(conn):
    assert estimate.per_item(conn, "identify", {"fast": True}) == estimate.DEFAULTS["identify:fast"]
    conn.execute("INSERT INTO jobs(kind,status,roots,params,total,done,elapsed,created_at,updated_at) "
                 "VALUES('identify','completed','[]','{\"fast\": true}',100,100,200,'','')")
    assert estimate.per_item(conn, "identify", {"fast": True}) == 2.0
    assert estimate.per_item(conn, "identify", {"fast": False}) == estimate.DEFAULTS["identify:full"]
    assert [estimate.fmt(x) for x in (0, 45, 75, 1200, 3900, None)] == \
        ["menos de 1 s", "45 s", "1 min 15 s", "20 min", "1 h 05 min", "calculando…"]


def test_scan_page_shows_search_estimates(app):
    h = app.get(f"/jobs/{app.sc}").text
    assert "Rápida" in h and "Completa" in h and "Levou" in h
