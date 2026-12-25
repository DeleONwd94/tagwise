from pathlib import Path

from fastapi.testclient import TestClient

from mlo import analyze, covers, organize
from mlo.scanner import scan_file
from mlo.web import create_app
from tests.conftest import make_wav


def _scan(client, folder):
    r = client.post("/scan", data={"roots": str(folder)}, follow_redirects=False)
    jid = int(r.headers["location"].rsplit("/", 1)[1])
    client.app.state.runner.wait(jid, 10)
    return jid


def test_clean_start_hides_old_session(tmp_path):
    make_wav(tmp_path / "M" / "a.wav", tags={"artist": "Zé", "title": "A"})
    data = tmp_path / "data"
    with TestClient(create_app(data)) as c:
        _scan(c, tmp_path / "M")
        assert "Última análise" in c.get("/").text
    with TestClient(create_app(data)) as c:  # "reabrir o app"
        home = c.get("/").text
        assert "Última análise" not in home and "Nenhuma tarefa nesta sessão" in home
        assert "Análise" in c.get("/settings").text  # continua no histórico
        c.post("/settings", data={"default_mode": "copy"})  # desliga a tela limpa
        assert "Última análise" in c.get("/").text


def test_settings_defaults_and_clear_history(tmp_path):
    make_wav(tmp_path / "M" / "a.wav", tags={"artist": "Zé", "title": "A"})
    with TestClient(create_app(tmp_path / "data")) as c:
        jid = _scan(c, tmp_path / "M")
        c.post("/settings", data={"clean_start": "1", "default_dest": str(tmp_path / "Org"),
                                  "default_mode": "move", "extras_lyrics": "1"})
        page = c.get(f"/organize?job={jid}").text
        assert str(tmp_path / "Org") in page
        assert 'name="lyrics" value="1" checked' in page and 'name="images" value="1" checked' not in page
        c.post("/settings/clear-history")
        assert c.app.state.runner.list_jobs() == []
        assert (tmp_path / "M" / "a.wav").exists()


def test_extras_images_and_lyrics(conn, tmp_path):
    src = tmp_path / "src" / "Album X"
    for i in (1, 2):
        make_wav(src / f"{i:02d} - Song {i}.wav", tags={"artist": "Ana", "album": "X", "title": f"Song {i}",
                                                        "tracknumber": str(i)})
    (src / "cover.jpg").write_bytes(b"\xff\xd8img")
    (src / "._cover.jpg").write_bytes(b"junk")
    (src / "01 - Song 1.lrc").write_text("[00:01]la", encoding="utf-8")
    for f in sorted(src.glob("*.wav")):
        scan_file(conn, f, None)
    conn.execute("INSERT INTO jobs(id,kind,status,roots,created_at,updated_at) VALUES(1,'scan','completed','[]','','')")
    conn.execute("UPDATE files SET job_id=1"); conn.commit()
    analyze.analyze_job(conn, 1)
    dest = tmp_path / "out"
    plan = organize.build_plan(conn, 1, str(dest), "artist_album", True, images=True, lyrics=True)
    extras = {Path(p["dst"]).name: p["kind"] for p in plan if p.get("kind")}
    assert extras == {"cover.jpg": "image", "01 - Song 1.lrc": "lyrics"}
    assert all(Path(p["dst"]).parent == dest / "Ana" / "X" for p in plan if p.get("kind"))
    assert not [p for p in organize.build_plan(conn, 1, str(dest), "artist_album") if p.get("kind")]


def test_covers_job(tmp_path, monkeypatch):
    for i in (1, 2):
        make_wav(tmp_path / "M" / f"{i}.wav", tags={"artist": "Ana", "album": "X", "title": f"S{i}"})
    seen = []
    monkeypatch.setattr(covers, "find_cover", lambda a, al, t=None: seen.append((a, al)) or "http://img/x.jpg")
    with TestClient(create_app(tmp_path / "data")) as c:
        jid = _scan(c, tmp_path / "M")
        r = c.post(f"/review/{jid}/covers", follow_redirects=False)
        cid = int(r.headers["location"].rsplit("/", 1)[1])
        c.app.state.runner.wait(cid, 10)
        assert "Capa encontrada para 2 de 2" in c.get(f"/jobs/{cid}/status").text
    assert seen == [("Ana", "X")]  # uma busca por álbum


def test_key_sources_only_when_configured(tmp_path, monkeypatch):
    from mlo import online
    with TestClient(create_app(tmp_path / "data")) as c:
        assert online.active_sources() == ["deezer", "itunes", "musicbrainz"]
        assert "Fontes de dados" in c.get("/settings").text
        c.post("/settings", data={"discogs_token": " abc ", "default_mode": "copy"})
        assert online.active_sources() == ["deezer", "itunes", "musicbrainz", "discogs"]
        assert online.KEYS["discogs_token"] == "abc"
        monkeypatch.setattr(online, "test_key", lambda s: "chave recusada")
        r = c.post("/api/test-key/lastfm", data={"value": "x"}).json()
        assert r == {"ok": False, "error": "chave recusada"}
        assert online.KEYS["lastfm_key"] == ""  # testar não salva
    assert "abc" not in (tmp_path / "data" / "library.db").read_bytes().decode("latin-1")


def test_discogs_track_parsing():
    from mlo import online
    rel = {"id": 7, "title": "Ao Vivo", "year": 2019, "styles": ["Sertanejo"], "uri": "https://d/7",
           "artists": [{"name": "Henrique & Juliano (2)", "join": ""}],
           "images": [{"uri": "https://img/big.jpg", "uri150": "https://img/s.jpg"}],
           "tracklist": [{"position": "1", "title": "Intro", "duration": "1:00", "type_": "track"},
                         {"position": "2", "title": "Liberdade Provisória", "duration": "3:05", "type_": "track"}]}
    it = online._discogs_track(rel, "Henrique e Juliano Liberdade Provisória")
    assert (it["title"], it["artist"], it["tracknumber"], it["duration"], it["date"]) == \
        ("Liberdade Provisória", "Henrique & Juliano", "2", 185, "2019")
    assert online.detail_of(it)["cover"] == "https://img/big.jpg"


def test_inplace_reorganize_and_undo(tmp_path):
    root = tmp_path / "Musicas"
    make_wav(root / "bagunca" / "faixa qualquer.wav",
             tags={"artist": "Ana", "album": "Disco", "title": "Canção", "tracknumber": "1"})
    (root / "bagunca" / "faixa qualquer.lrc").write_text("[00:01]la", encoding="utf-8")
    make_wav(root / "Ana" / "Disco" / "02 - Outra.wav",
             tags={"artist": "Ana", "album": "Disco", "title": "Outra", "tracknumber": "2"})
    with TestClient(create_app(tmp_path / "data")) as c:
        jid = _scan(c, root)
        page = c.get(f"/organize?job={jid}&mode=inplace&preview=1&write_tags=1&skip_dups=1&lyrics=1").text
        assert "Reorganizar 1 músicas" in page and "mexe nos seus arquivos originais" in page
        r = c.post("/organize", data={"job": jid, "dest": "", "pattern": "artist_album", "mode": "inplace",
                                      "write_tags": "1", "skip_dups": "1", "lyrics": "1"}, follow_redirects=False)
        oid = int(r.headers["location"].rsplit("/", 1)[1])
        c.app.state.runner.wait(oid, 10)
        assert (root / "Ana" / "Disco" / "01 - Canção.wav").exists()
        assert (root / "Ana" / "Disco" / "01 - Canção.lrc").exists()
        assert (root / "Ana" / "Disco" / "02 - Outra.wav").exists()  # já estava certo: fica
        assert not (root / "bagunca").exists()  # pasta antiga vazia foi removida
        r = c.post(f"/jobs/{oid}/undo", follow_redirects=False)
        c.app.state.runner.wait(int(r.headers["location"].rsplit("/", 1)[1]), 10)
    assert (root / "bagunca" / "faixa qualquer.wav").exists()
    assert (root / "bagunca" / "faixa qualquer.lrc").exists()
    assert (root / "Ana" / "Disco" / "02 - Outra.wav").exists()


def test_inplace_same_name_versions_stay_put(conn, tmp_path):
    """Duas versões com as mesmas tags ('X.wav' e 'X (2).wav') já no lugar: nenhuma vira '(2) (2)'."""
    d = tmp_path / "Ana" / "Disco"
    tags = {"artist": "Ana", "album": "Disco", "title": "Song", "tracknumber": "13"}
    make_wav(d / "13 - Song.wav", 1, tags)
    make_wav(d / "13 - Song (2).wav", 8, tags)  # duração diferente: não é duplicata
    for f in sorted(d.glob("*.wav")):
        scan_file(conn, f, None)
    conn.execute("INSERT INTO jobs(id,kind,status,roots,created_at,updated_at) VALUES(1,'scan','completed','[]','','')")
    conn.execute("UPDATE files SET job_id=1"); conn.commit()
    analyze.analyze_job(conn, 1)
    plan = organize.build_plan(conn, 1, str(tmp_path), "artist_album")
    assert [p.get("same") for p in plan] == [True, True], plan


def test_lyrics_planned_once_for_same_stem(tmp_path):
    """'X.flac' e 'X.mp3' na mesma pasta dividem 'X.lrc': a letra vai uma vez só."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "01 - A.lrc").write_text("la", encoding="utf-8")
    plan = [{"src": str(src / "01 - A.flac"), "dst": str(tmp_path / "o" / "01 - A.flac"), "status": "ok"},
            {"src": str(src / "01 - A.mp3"), "dst": str(tmp_path / "o" / "01 - A.mp3"), "status": "ok"}]
    extras = organize.extra_items(plan, images=False, lyrics=True)
    assert len(extras) == 1 and extras[0]["dst"].endswith("01 - A.lrc")


def test_is_remote():
    assert organize.is_remote(Path("//TRUENAS/musica/x.flac"))
    assert not organize.is_remote(Path(r"C:\Users\x.flac"))


def test_confirm_uses_saved_data_without_deezer(conn, tmp_path, monkeypatch):
    from mlo import online
    make_wav(tmp_path / "a.wav", 3, {"artist": "Ana", "title": "Canção"})
    scan_file(conn, tmp_path / "a.wav", None)
    conn.execute("INSERT INTO jobs(id,kind,status,roots,created_at,updated_at) VALUES(1,'scan','completed','[]','','')")
    conn.execute("UPDATE files SET job_id=1"); conn.commit()
    analyze.analyze_job(conn, 1)
    fid = conn.execute("SELECT id FROM files").fetchone()[0]
    online.apply_details(conn, fid, {"album": "Disco"}, only_missing=True, source="deezer")  # achado no modo rápido
    monkeypatch.setattr(online, "search", lambda *a: (_ for _ in ()).throw(AssertionError("não deve ir ao Deezer")))
    monkeypatch.setattr(online, "search_musicbrainz", lambda q, n: [{"title": "Canção", "artist": "Ana", "duration": 3}])
    monkeypatch.setattr(online.time, "sleep", lambda s: None)
    assert online.confirm_file(conn, fid)
    p = conn.execute("SELECT * FROM proposals WHERE file_id=?", (fid,)).fetchone()
    assert p["confidence"] == 100 and p["source"] == "deezer" and p["album"] == "Disco"
    assert "Deezer + MusicBrainz" in p["issues"]
    assert not online.confirm_file(conn, fid)  # já confirmada: não repete
