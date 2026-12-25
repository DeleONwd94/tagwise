"""Som na análise: impressão digital guardada e conferência com a prévia."""
import json
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mlo import db, online, perf, sound
from mlo.web import create_app
from tests.conftest import make_wav

RNG = np.random.default_rng(1)
SONG = RNG.integers(0, 2**32, 1500, dtype=np.uint32)
CLIP = SONG[400:620].copy()
OTHER = RNG.integers(0, 2**32, 220, dtype=np.uint32)


def test_distance():
    assert sound.distance(SONG.tobytes(), CLIP.tobytes()) == 0
    assert sound.distance(SONG.tobytes(), OTHER.tobytes()) > 0.35
    assert sound.distance(SONG[:100].tobytes(), CLIP.tobytes()) is None  # música menor que a prévia
    assert sound.distance(b"", CLIP.tobytes()) is None
    assert sound.distance(SONG.tobytes(), SONG[:20].tobytes()) is None   # prévia curta demais
    flat = np.full(1500, 7, np.uint32)
    assert sound.distance(flat.tobytes(), flat[:220].tobytes()) is None  # silêncio não confirma nada


P = {"title": "Estrela", "artist": "Rey", "album": "X", "_song": lambda: SONG.tobytes()}


def _c(i, url="o", **k):
    return {"source": "deezer", "id": str(i), "title": "Estrela", "artist": "Rey", "album": "A", "duration": 200,
            "preview": url, **k}


@pytest.fixture
def prev(monkeypatch):
    def clip(url):
        if url == "erro":
            return None
        return {"o": OTHER, "c": CLIP}[url].tobytes()
    monkeypatch.setattr(sound, "preview", clip)
    for s in ("itunes", "musicbrainz"):
        monkeypatch.setitem(online.SEARCHERS, s, lambda q, n=5: [])
    monkeypatch.setattr(online, "active_sources", lambda: ["deezer", "itunes", "musicbrainz"])
    monkeypatch.setattr(online, "track_details", lambda i: {"title": "Estrela", "artist": "Rey", "album": i})


def _deezer(monkeypatch, *cands):
    monkeypatch.setattr(online, "search", lambda q, n=8: list(cands))


def test_sound_picks_the_right_version(prev, monkeypatch):
    _deezer(monkeypatch, _c(1), _c(2, "c"))
    src, d, _ = online.find_match(P, 200)
    assert d["album"] == "2" and d["sound"] == "ok"


def test_mismatch_is_not_filled_even_if_other_source_accepts(prev, monkeypatch):
    _deezer(monkeypatch, _c(1))
    monkeypatch.setitem(online.SEARCHERS, "musicbrainz", lambda q, n=5: [_c(9, None, source="musicbrainz")])
    for fast in (True, False):
        with pytest.raises(online.SoundMismatch):
            online.find_match(P, 200, fast)


def test_other_source_can_confirm(prev, monkeypatch):
    _deezer(monkeypatch, _c(1))
    monkeypatch.setitem(online.SEARCHERS, "itunes", lambda q, n=5: [_c(3, "c", source="itunes", album="Certo")])
    src, d, agree = online.find_match(P, 200)
    assert src == "itunes" and d["album"] == "Certo" and agree == []


@pytest.mark.parametrize("url", [None, "erro"])
def test_without_preview_works_as_before(prev, monkeypatch, url):
    _deezer(monkeypatch, _c(1, url))
    assert online.find_match(P, 200)[1]["sound"] == "none"


def test_unreadable_song_works_as_before(prev, monkeypatch):
    _deezer(monkeypatch, _c(1))
    assert online.find_match(dict(P, _song=lambda: None), 200)[1]["sound"] == "none"


# ---------- etapa 2 ----------
@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(online, "reachable", lambda: True)
    monkeypatch.setattr(sound, "raw", lambda p, length=0: SONG.tobytes())
    for i in range(1, 4):
        make_wav(tmp_path / "m" / "D" / f"0{i} T{i}.wav", 1 + i, {"title": f"T{i}", "artist": "Ana"})
    with TestClient(create_app(tmp_path / "data")) as c:
        c.r, c.m = c.app.state.runner, tmp_path / "m"
        c.sc = c.r.start_scan([c.m])
        c.r.wait(c.sc, 20)
        c.db = db.connect(tmp_path / "data" / "library.db")
        yield c
        c.db.close()


def _sound_jobs(c, n=1):
    for _ in range(100):
        js = [j for j in c.r.list_jobs(50) if j["kind"] == "sound"]
        if len(js) >= n and all(j["status"] not in ("queued", "running") for j in js):
            return js
        time.sleep(0.1)
    raise AssertionError("etapa do som não rodou")


def test_scan_starts_sound_by_itself(app):
    j = _sound_jobs(app)[0]
    assert j["status"] == "completed" and j["total"] == 3
    rows = app.db.execute("SELECT sound, quality FROM files").fetchall()
    assert all(r["sound"] == SONG.tobytes() and r["quality"] is not None for r in rows)
    assert "Som não confirma" in app.get(f"/review?job={app.sc}").text
    s2 = app.r.start_scan([app.m])
    app.r.wait(s2, 20)  # nada novo: não cria tarefa
    time.sleep(0.5)
    assert len(_sound_jobs(app)) == 1


def test_changed_file_is_read_again(app):
    _sound_jobs(app)
    make_wav(app.m / "D" / "01 T1.wav", 9, {"title": "Outra", "artist": "Ana"})
    s2 = app.r.start_scan([app.m])
    app.r.wait(s2, 20)
    assert _sound_jobs(app, 2)[0]["total"] == 1


def test_file_changed_while_reading_is_not_saved(app, monkeypatch):
    _sound_jobs(app)
    app.db.execute("UPDATE files SET sound=NULL")
    app.db.commit()

    def raw(p, length=0):
        if "T1" in str(p):
            make_wav(p, 12, {"title": "X", "artist": "Y"})
        return SONG.tobytes()
    monkeypatch.setattr(sound, "raw", raw)
    j = app.r.start_simple("sound", app.sc)
    app.r.wait(j, 20)
    assert app.db.execute("SELECT COUNT(*) FROM files WHERE sound IS NULL").fetchone()[0] == 1


def test_bad_audio_not_repeated_but_missing_file_is(app, monkeypatch):
    _sound_jobs(app)
    app.db.execute("UPDATE files SET sound=NULL")
    app.db.commit()
    (app.m / "D" / "02 T2.wav").unlink()

    def raw(p, length=0):
        raise RuntimeError("não foi possível ler o áudio")
    monkeypatch.setattr(sound, "raw", raw)
    j = app.r.start_simple("sound", app.sc)
    app.r.wait(j, 20)
    assert app.r.get(j)["errors"] == 1
    assert sorted((r[0] is None) for r in app.db.execute("SELECT sound FROM files")) == [False, False, True]


def test_cancel_and_resume_keeps_what_was_done(app):
    _sound_jobs(app)
    app.db.execute("UPDATE files SET sound=NULL WHERE path LIKE '%T3%'")
    app.db.commit()
    j = _sound_jobs(app)[0]["id"]
    app.r._launch(j)
    app.r.wait(j, 20)
    assert app.r.get(j)["total"] == 1


def _search(c, scope="all"):
    c.post(f"/review/{c.sc}/identify", data={"scope": scope})
    j = next(x["id"] for x in c.r.list_jobs(5) if x["kind"] == "identify")
    c.r.wait(j, 20)
    return c.r.get(j)


def test_search_warns_and_does_not_fill(app, monkeypatch):
    _sound_jobs(app)

    def fm(p, d, fast=False):
        assert p["_song"]() == SONG.tobytes()
        raise online.SoundMismatch({"artist": "Bia", "title": "Imperfeita", "source": "deezer"})
    monkeypatch.setattr(online, "find_match", fm)
    assert "3 com nome igual, mas som diferente" in _search(app)["message"]
    rows = app.db.execute("SELECT * FROM proposals").fetchall()
    assert all(r["artist"] == "Ana" and r["source"] == "local" and r["online_status"] == "unsure" and
               r["confidence"] < 90 for r in rows)
    assert "Nome bate, som não confirma" in app.get(f"/review?job={app.sc}&filter=unsure").text
    app.post(f"/review/{app.sc}/reanalyze")
    r = app.db.execute("SELECT issues, confidence FROM proposals").fetchone()
    assert "Nome bate, som não confirma" in r["issues"] and r["confidence"] <= 60
    # achada depois: o aviso some
    monkeypatch.setattr(online, "find_match", lambda p, d, fast=False: ("deezer", {"sound": "ok", "genre": "X"}, []))
    _search(app)
    iss = json.loads(app.db.execute("SELECT issues FROM proposals").fetchone()[0])
    assert "Som confirmado" in iss and not any(i.startswith("Nome bate") for i in iss)


def test_song_is_computed_on_demand(app):
    _sound_jobs(app)
    app.db.execute("UPDATE files SET sound=NULL")
    app.db.commit()
    f = app.db.execute("SELECT id, path FROM files").fetchone()
    r = {"file_id": f["id"], "path": f["path"]}
    assert app.r._song(r) == SONG.tobytes() and r["_new_sound"] == SONG.tobytes()


def test_manual_search_shows_sound(app, monkeypatch):
    _sound_jobs(app)
    monkeypatch.setattr(sound, "preview", lambda u: {"o": OTHER, "c": CLIP}[u].tobytes())
    monkeypatch.setattr(online, "search_all", lambda q, d, r: (
        [dict(_c(1), agree=[], diff=0), dict(_c(2, "c"), agree=[], diff=0)], []))
    h = app.get("/files/1/online").text
    assert h.count("som confere") == 1 and h.count("som diferente") == 1


def test_parallel_uses_the_whole_computer(monkeypatch):
    monkeypatch.setattr(perf.os, "cpu_count", lambda: 16)
    assert perf.workers(False, "cpu") == 16
    assert perf.workers(False, "cpu", spinning=True) <= 4
