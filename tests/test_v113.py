"""v1.1.3: letras mais flexíveis, Vagalume, capas da pasta e busca automática de capa e letra."""
import time

import pytest
from fastapi.testclient import TestClient

from mlo import covers, db, online
from mlo.jobs import JobRunner
from mlo.web import create_app
from tests.conftest import make_wav

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100


# ---------- letras ----------
class Resp:
    def __init__(self, data, code=200):
        self.data, self.status_code, self.headers = data, code, {}

    def raise_for_status(self):
        if self.status_code != 200:
            raise RuntimeError(self.status_code)

    def json(self):
        return self.data


@pytest.fixture
def web(monkeypatch):
    """Respostas falsas: get (exata), search (aproximada) e vagalume."""
    state = {"get": Resp({}, 404), "search": Resp([]), "vagalume": Resp({"type": "notfound"}), "urls": []}

    class C:
        def get(self, url, **k):
            state["urls"].append(url)
            return state["search" if "search" in url and "lrclib" in url else
                         "vagalume" if "vagalume" in url else "get"]
    monkeypatch.setattr(online, "client", lambda: C())
    monkeypatch.setattr(online, "LRCLIB_RATE", online.Rate(10000))
    monkeypatch.setattr(online, "VAGALUME_RATE", online.Rate(10000))
    monkeypatch.setitem(online.KEYS, "vagalume_key", "")
    return state


SYNC = "[00:01.00]la\n[00:02.00]lá"


def _hit(dur, title="Adultério (Ao Vivo) (Ao Vivo)", artist="Pedro Paulo & Alex", plain=None):
    return {"artistName": artist, "trackName": title, "duration": dur, "syncedLyrics": SYNC, "plainLyrics": plain}


ADULT = {"artist": "Pedro Paulo & Alex", "title": "Adultério - Ao Vivo"}


def test_lyrics_same_duration_is_synced(web):
    web["search"] = Resp([_hit(181)])
    assert online.find_lyrics(ADULT, 180) == SYNC


def test_lyrics_other_duration_is_text_only(web):
    web["search"] = Resp([_hit(173)])
    assert online.find_lyrics(ADULT, 180) == "la\nlá"
    web["search"] = Resp([_hit(173, plain="texto")])
    assert online.find_lyrics(ADULT, 180) == "texto"


def test_lyrics_refuses_other_song_artist_or_length(web):
    for h in (_hit(181, title="Adultério 2"), _hit(181, artist="Outro"), _hit(300), _hit(181, title="Outra")):
        web["search"] = Resp([h])
        assert online.find_lyrics(ADULT, 180) is None


def test_lyrics_with_guest_and_several_artists(web):
    web["search"] = Resp([_hit(177, title="Peão Não Sofre", artist="Luan Pereira")])
    assert online.find_lyrics({"artist": "Luan Pereira ft. Léo e Raphael", "title": "Peão Não Sofre"}, 178) == SYNC
    web["search"] = Resp([_hit(192, title="Chapéu e Lingerie (Ao Vivo)")])
    assert online.find_lyrics({"artist": "Pedro Paulo & Alex, Loubet", "title": "Chapéu e Lingerie - Ao Vivo"}, 193)


def test_vagalume_only_with_key_and_exact(web):
    web["vagalume"] = Resp({"type": "exact", "art": {"name": "Pedro Paulo e Alex"},
                            "mus": [{"name": "Adultério", "text": "letra vagalume"}]})
    assert online.find_lyrics(ADULT, 180) is None
    assert not any("vagalume" in u for u in web["urls"])
    online.KEYS["vagalume_key"] = "k"
    assert online.find_lyrics(ADULT, 180) == "letra vagalume"
    web["vagalume"].data["type"] = "aprox"
    assert online.find_lyrics(ADULT, 180) is None


def test_vagalume_down_is_not_notfound(web):
    online.KEYS["vagalume_key"] = "k"
    web["vagalume"] = Resp({}, 503)
    with pytest.raises(online.SearchError):
        online.find_lyrics(ADULT, 180)
    assert "fora do ar" in online.test_key("vagalume")
    web["search"] = Resp([_hit(181)])
    assert online.find_lyrics(ADULT, 180) == SYNC  # achou no LRCLIB: nem precisa


# ---------- capas ----------
def test_cover_must_be_of_the_same_album(monkeypatch):
    monkeypatch.setattr(online, "active_sources", lambda: [])
    monkeypatch.setattr(online, "itunes_get", lambda p, q: {"results": []})

    def dz(path, q):
        if "album" in path:
            return {"data": [{"title": "Outro Disco", "artist": {"name": "Zé Vaqueiro"}, "cover_xl": "errada"},
                             {"title": "Muído (Ao Vivo)", "artist": {"name": "Zé Vaqueiro"}, "cover_xl": "certa"}]}
        return {"data": [{"title": "Outra", "artist": {"name": "Zé Vaqueiro"}, "album": {"cover_xl": "errada2"}}]}
    monkeypatch.setattr(online, "deezer_get", dz)
    assert covers.find_cover("Ze Vaqueiro", "Muído") == "certa"
    assert covers.find_cover("Ze Vaqueiro", "Previas do Diamante", "Te amo") is None


def test_folder_image(tmp_path):
    for n in ("a.jpg", "cd_cover.jpeg", "encarte.png"):
        (tmp_path / n).write_bytes(JPEG)
    assert covers.folder_image(tmp_path).name == "cd_cover.jpeg"
    (tmp_path / "cd_cover.jpeg").unlink()
    assert covers.folder_image(tmp_path) is None  # várias sem nome de capa: não adivinha
    (tmp_path / "encarte.png").unlink()
    assert covers.folder_image(tmp_path).name == "a.jpg"  # só uma imagem


def test_embed_from_folder_image(tmp_path):
    img = tmp_path / "cover.jpg"
    img.write_bytes(JPEG)
    f = make_wav(tmp_path / "a.wav", tags={"title": "X"})
    assert covers.embed(f, "file:" + str(img)) is None
    assert covers.embedded(f) == JPEG


# ---------- automático ----------
@pytest.fixture
def app(tmp_path, monkeypatch, request):
    monkeypatch.setattr(online, "reachable", lambda: True)
    monkeypatch.setattr(JobRunner, "_auto_sound", lambda self, j: None)
    monkeypatch.setattr(covers, "find_cover", lambda a, b, t=None: None)
    monkeypatch.setattr(online, "find_match", lambda p, d, fast=False: None)
    for i in range(1, 4):
        make_wav(tmp_path / "m" / "D" / f"0{i} T{i}.wav", 1 + i, {"title": f"T{i}", "artist": "Ana", "album": "D"})
    (tmp_path / "m" / "D" / "cd_cover.jpeg").write_bytes(JPEG)
    (tmp_path / "m" / "D" / "03 T3.lrc").write_text("la", encoding="utf-8")
    with TestClient(create_app(tmp_path / "data")) as c:
        c.r, c.m = c.app.state.runner, tmp_path / "m"
        c.sc = c.r.start_scan([c.m])
        c.r.wait(c.sc, 20)
        c.db = db.connect(tmp_path / "data" / "library.db")
        yield c
        c.db.close()


def _identify(c):
    c.post(f"/review/{c.sc}/identify", data={"scope": "all"})
    j = next(x["id"] for x in c.r.list_jobs(9) if x["kind"] == "identify")
    c.r.wait(j, 20)
    for _ in range(100):
        js = c.r.list_jobs(50)
        if all(x["status"] not in ("queued", "running") for x in js):
            return js
        time.sleep(0.1)
    raise AssertionError("tarefas não terminaram")


@pytest.mark.auto_extras
def test_search_brings_cover_and_lyrics(app, monkeypatch):
    asked = []
    monkeypatch.setattr(online, "find_lyrics", lambda p, d: asked.append(p["title"]) or
                        ("letra" if p["title"] == "T1" else None))
    js = _identify(app)
    msg = next(j["message"] for j in js if j["kind"] == "lyrics")
    assert "1 nova" in msg and "1 já tinham" in msg and "1 não existem" in msg
    assert sorted(asked) == ["T1", "T2"]
    cv = [r[0] for r in app.db.execute("SELECT cover FROM proposals")]
    assert all(x and x.startswith("file:") and x.endswith("cd_cover.jpeg") for x in cv)
    asked.clear()
    _identify(app)
    assert asked == []  # não pergunta de novo sozinho o que não existe
    j = app.r.start_simple("lyrics", app.sc)
    app.r.wait(j, 20)
    assert asked == ["T2"]  # no botão, sim


@pytest.mark.auto_extras
def test_can_be_turned_off(app, monkeypatch):
    app.post("/settings", data={"vagalume_key": " abc "})  # auto_extras desmarcado
    assert online.KEYS["vagalume_key"] == "abc"
    js = _identify(app)
    assert not [j for j in js if j["kind"] in ("lyrics", "covers")]
    online.KEYS["vagalume_key"] = ""


def test_folder_image_not_used_when_folder_mixes_albums(app):
    app.db.execute("UPDATE proposals SET album='Outro' WHERE title='T2'")
    app.db.commit()
    j = app.r.start_covers(app.sc)
    app.r.wait(j, 20)
    assert app.db.execute("SELECT COUNT(*) FROM proposals WHERE cover IS NOT NULL").fetchone()[0] == 0


def test_review_shows_embedded_cover_and_existing_lyrics(app):
    f = app.db.execute("SELECT id, path FROM files WHERE path LIKE '%T3%'").fetchone()
    covers.embed(f["path"], "file:" + str(app.m / "D" / "cd_cover.jpeg"))
    h = app.get(f"/review?job={app.sc}").text
    assert f"/files/{f['id']}/cover" in h and h.count("📝 letra<") == 1
    r = app.get(f"/files/{f['id']}/cover")
    assert r.content == JPEG and r.headers["content-type"] == "image/jpeg"
    other = app.db.execute("SELECT id FROM files WHERE path LIKE '%T1%'").fetchone()[0]
    assert app.get(f"/files/{other}/cover").status_code == 404


@pytest.mark.auto_extras
def test_use_this_fetches_lyrics(app, monkeypatch):
    monkeypatch.setattr(online, "find_lyrics", lambda p, d: "letra de " + p["title"])
    monkeypatch.setattr(online, "details", lambda s, i: {"title": "Nova", "artist": "Ana"})
    app.db.execute("UPDATE proposals SET lyrics='antiga'")
    app.db.commit()
    fid = app.db.execute("SELECT file_id FROM proposals WHERE title='T1'").fetchone()[0]
    h = app.post(f"/files/{fid}/online/deezer/9", data={}).text
    assert f'hx-get="/files/{fid}/row"' in h
    for _ in range(50):
        got = app.db.execute("SELECT lyrics FROM proposals WHERE file_id=?", (fid,)).fetchone()[0]
        if got == "letra de Nova":
            break
        time.sleep(0.1)
    assert got == "letra de Nova"


def test_move_waits_songs_before_moving_the_image(app):
    j = app.r.start_covers(app.sc)
    app.r.wait(j, 20)
    o = app.r.start_organize(app.sc, str(app.m.parent / "out"), "artist_album", "move", True, True, images=True)
    app.r.wait(o, 30)
    songs = list((app.m.parent / "out").rglob("*.wav"))
    assert len(songs) == 3 and all(covers.embedded(s) == JPEG for s in songs)


def test_album_never_gets_the_cover_of_one_song(app, monkeypatch):
    """Caso real: as Prévias ganhavam todas a capa do single de uma delas."""
    monkeypatch.setattr(covers, "find_cover", lambda a, b, t=None: "single" if t else None)
    j = app.r.start_covers(app.sc)
    app.r.wait(j, 20)
    assert all(r[0].startswith("file:") for r in app.db.execute("SELECT cover FROM proposals"))
    app.db.execute("UPDATE proposals SET cover=NULL")
    app.db.commit()
    (app.m / "D" / "cd_cover.jpeg").unlink()
    j = app.r.start_covers(app.sc)
    app.r.wait(j, 20)
    assert all(r[0] is None for r in app.db.execute("SELECT cover FROM proposals"))
