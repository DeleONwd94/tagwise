"""v1.2: o ID do MusicBrainz gravado nas músicas (pelo Picard) vale como o Picard: 1 pedido por álbum."""
import json
from pathlib import Path

import httpx
import pytest
from mutagen.easymp4 import EasyMP4Tags
from mutagen.flac import FLAC
from mutagen.id3 import ID3, TIT2, TXXX, UFID
from mutagen.mp4 import MP4FreeForm, MP4Tags
from mutagen.wave import WAVE

import mlo
from mlo import db, mb, online, organize, tags
from mlo.jobs import JobRunner
from tests.conftest import make_wav
from tests.test_v11 import make_flac

IDS = {"mb_recording": "rec-0", "mb_release": "rel-1", "mb_releasegroup": "rg-1", "mb_artist": "art-1",
       "acoustid": "ac-0"}


def make_mp3(path: Path, frames: int = 40) -> Path:
    """MP3 mínimo (quadros de silêncio MPEG-1 Layer III, 128 kbps, 44,1 kHz)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((b"\xff\xfb\x90\x00" + b"\x00" * 413) * frames)
    return path


def id3_mbids(t, rid="rec-0", rel="rel-1"):
    if rid:
        t.add(UFID(owner="http://musicbrainz.org", data=rid.encode()))
    for desc, v in (("MusicBrainz Album Id", rel), ("MusicBrainz Release Group Id", "rg-1"),
                    ("MusicBrainz Artist Id", "art-1"), ("Acoustid Id", "ac-0")):
        if v:
            t.add(TXXX(encoding=3, desc=desc, text=[v]))


# ---------- leitura ----------
def test_read_mbids_flac_mp3_m4a(tmp_path):
    assert tags.MBID_KEYS == ("mb_recording", "mb_release", "mb_releasegroup", "mb_artist", "acoustid")
    f = make_flac(tmp_path / "a.flac", 1, {"title": "A", "musicbrainz_trackid": "rec-0", "musicbrainz_albumid": "rel-1",
                                          "musicbrainz_releasegroupid": "rg-1",
                                          "musicbrainz_artistid": ["art-1", "art-2"], "acoustid_id": "ac-0",
                                          "musicbrainz_releasetrackid": "ignorar"})
    r = tags.read_tags(f)
    assert {k: r.extras[k] for k in tags.MBID_KEYS} == IDS and r.tags["title"] == "A"

    p = make_mp3(tmp_path / "a.mp3")
    t = ID3()
    t.add(TIT2(encoding=3, text="B"))
    id3_mbids(t)
    t.save(str(p))
    r = tags.read_tags(p)
    assert r.error is None and r.tags["title"] == "B"
    assert {k: r.extras[k] for k in tags.MBID_KEYS} == IDS

    w = make_wav(tmp_path / "a.wav", tags={"title": "C"})  # WAV: ID3 bruto (sem modo "easy")
    a = WAVE(str(w))
    id3_mbids(a.tags)
    a.save()
    r = tags.read_tags(w)
    assert r.tags["title"] == "C" and {k: r.extras[k] for k in tags.MBID_KEYS} == IDS

    # M4A: sem arquivo de exemplo; o leitor é o mesmo para as tags "easy" e as cruas
    e = EasyMP4Tags()
    for k, n in (("musicbrainz_trackid", "rec-0"), ("musicbrainz_albumid", "rel-1"),
                 ("musicbrainz_releasegroupid", "rg-1"), ("musicbrainz_artistid", "art-1"), ("acoustid_id", "ac-0")):
        e[k] = n
    assert tags.read_mbids(e) == IDS
    raw = MP4Tags()
    for desc, v in (("MusicBrainz Track Id", "rec-0"), ("MusicBrainz Album Id", "rel-1"),
                    ("MusicBrainz Release Group Id", "rg-1"), ("MusicBrainz Artist Id", "art-1"),
                    ("Acoustid Id", "ac-0")):
        raw["----:com.apple.iTunes:" + desc] = [MP4FreeForm(v.encode())]
    assert tags.read_mbids(raw) == IDS
    assert tags.read_mbids(MP4Tags()) == dict.fromkeys(tags.MBID_KEYS)


def test_mbids_stored_by_scan_and_analysis(conn, tmp_path):
    from mlo.scanner import scan_file
    from tests.test_v11 import _job
    w = make_wav(tmp_path / "m" / "01 - T.wav", tags={"title": "T", "artist": "A"})
    a = WAVE(str(w))
    id3_mbids(a.tags)
    a.save()
    scan_file(conn, w, None)
    o = dict(conn.execute("SELECT * FROM tags_original").fetchone())
    assert {k: o[k] for k in tags.MBID_KEYS} == IDS
    _job(conn)
    p = dict(conn.execute("SELECT * FROM proposals").fetchone())
    assert {k: p[k] for k in tags.MBID_KEYS} == IDS


def test_user_agent_has_contact(monkeypatch):
    monkeypatch.setattr(online, "_client", None)
    ua = online.client().headers["User-Agent"]
    assert ua == f"Tagwise/{mlo.__version__} ( https://github.com/DeleONwd94/tagwise-releases )"
    online._client = None


# ---------- pesquisa online pelo ID ----------
AC = [{"name": "Banda", "joinphrase": "", "artist": {"id": "art-1", "name": "Banda"}}]


def full_release(n=12, length=1000, titles=None):
    return {"id": "rel-1", "title": "Disco Certo", "date": "2001-05-02", "barcode": "123", "status": "Official",
            "artist-credit": AC, "label-info": [{"label": {"name": "Selo"}}],
            "release-group": {"id": "rg-1", "primary-type": "Album", "secondary-types": []},
            "media": [{"position": 1, "track-count": n, "tracks": [
                {"number": str(i + 1), "position": i + 1, "length": length,
                 "title": (titles or {}).get(i, f"Música {i}"), "artist-credit": AC,
                 "recording": {"id": f"rec-{i}", "title": f"Música {i}", "length": length, "artist-credit": AC}}
                for i in range(n)]}]}


def serve(full: dict, calls: list | None = None):
    """_mb_get falso: a busca de gravações (como a real: cada gravação com o lançamento e só a
    faixa dela) e a consulta do lançamento completo."""
    def fake(path, params):
        if calls is not None:
            calls.append(path)
        if path == f"release/{full['id']}":
            return full
        assert path == "recording", path
        ids = params["query"][len("rid:("):-1].split(" OR ")
        out = []
        for m in full["media"]:
            for t in m["tracks"]:
                if t["recording"]["id"] in ids:
                    entry = {k: full[k] for k in ("id", "title", "date", "status", "release-group")}
                    entry["track-count"] = m["track-count"]
                    entry["media"] = [{"position": m["position"], "track-count": m["track-count"], "track": [
                        {k: t[k] for k in ("number", "position", "title", "length")}]}]
                    out.append({**t["recording"], "releases": [entry]})
        return {"recordings": out}
    return fake


def _404():
    req = httpx.Request("GET", "http://x")
    return httpx.HTTPStatusError("404", request=req, response=httpx.Response(404, request=req))


@pytest.fixture
def lib(tmp_path, monkeypatch):
    """n músicas de 1 s com o ID do MusicBrainz nas tags (álbum com outra grafia que a oficial)."""
    def build(n=12, release=True, recording=True):
        p = tmp_path / "j.db"
        c = db.connect(p); db.migrate(c); c.close()
        runner = JobRunner(p)
        for i in range(n):
            w = make_wav(tmp_path / "m" / f"{i + 1:02d} - Música {i}.wav",
                         tags={"title": f"Música {i}", "artist": "Banda", "album": "Disco"})
            a = WAVE(str(w))
            id3_mbids(a.tags, rid=f"rec-{i}" if recording else None, rel="rel-1" if release else None)
            a.save()
        j = runner.start_scan([tmp_path / "m"]); runner.wait(j, 20)
        return runner, j
    mb._releases.clear()
    monkeypatch.setattr(online, "reachable", lambda: True)
    calls = {"mb": [], "find": []}

    def find(prop, dur, fast=False):
        calls["find"].append((prop["file_id"], fast))
        return None
    monkeypatch.setattr(online, "find_match", find)
    return build, calls


def _props(runner):
    c = db.connect(runner.db_path)
    try:
        return [dict(r) for r in c.execute("SELECT * FROM proposals ORDER BY file_id")]
    finally:
        c.close()


def test_mbid_fast_path_one_request_per_album(lib, monkeypatch):
    build, calls = lib
    runner, scan = build(12)

    monkeypatch.setattr(online, "_mb_get", serve(full_release(), calls["mb"]))
    i = runner.start_identify(scan, scope="missing", fast=True); runner.wait(i, 30)
    job = runner.get(i)
    assert job["status"] == "completed", job
    assert calls["mb"] == ["recording"] and calls["find"] == []  # 1 busca, nenhum lançamento
    assert job["message"].startswith("12 de 12 músicas encontradas online")
    ps = _props(runner)
    assert len(ps) == 12 and all(p["confidence"] == 100 and p["online_status"] == "found" for p in ps)
    assert all(p["source"] == "musicbrainz" for p in ps)
    p = next(p for p in ps if p["title"] == "Música 3")
    assert "Confirmado pelo ID do MusicBrainz" in json.loads(p["issues"])
    assert not any(i.startswith(("Confirmado no", "Online diz")) for i in json.loads(p["issues"]))
    assert (p["album"], p["tracknumber"]) == ("Disco", "4")  # só completa o que falta
    assert (p["tracktotal"], p["date"], p["releasetype"]) == ("12", "2001-05-02", "album")
    assert (p["mb_recording"], p["mb_release"], p["mb_releasegroup"]) == ("rec-3", "rel-1", "rg-1")


def test_mbid_fill_cover_genre_when_not_fast(lib, monkeypatch):
    build, calls = lib
    runner, scan = build(2)
    monkeypatch.setattr(online, "_mb_get", serve(full_release(2)))

    def find(prop, dur, fast=False):
        calls["find"].append((prop["file_id"], fast))
        return "deezer", {"title": "X", "album": "Disco", "genre": "Rock", "cover": "http://c/x.jpg",
                          "label": "Outro"}, []
    monkeypatch.setattr(online, "find_match", find)
    i = runner.start_identify(scan, scope="missing"); runner.wait(i, 30)
    assert runner.get(i)["status"] == "completed"
    assert sorted(calls["find"]) == [(1, True), (2, True)]
    for p in _props(runner):
        assert (p["genre"], p["cover"]) == ("Rock", "http://c/x.jpg") and p["label"] != "Outro"
        assert p["source"] == "musicbrainz" and p["confidence"] == 100 and p["title"].startswith("Música")


def test_mbid_conflict_is_a_difference(lib, monkeypatch):
    """O ID diz outro título/faixa: o arquivo fica como está, mas vira “Diferenças” (90, não 100)."""
    build, calls = lib
    runner, scan = build(3)
    rel = full_release(3, titles={1: "Outra Coisa"})
    rel["media"][0]["tracks"][2]["position"] = 9
    rel["media"][0]["tracks"][2]["number"] = "9"
    monkeypatch.setattr(online, "_mb_get", serve(rel))
    i = runner.start_identify(scan, scope="missing", fast=True); runner.wait(i, 30)
    job = runner.get(i)
    assert job["status"] == "completed", job
    assert "2 com diferenças" in job["message"] and job["message"].startswith("3 de 3")
    ps = {p["mb_recording"]: p for p in _props(runner)}
    ok, title, track = ps["rec-0"], ps["rec-1"], ps["rec-2"]
    assert ok["confidence"] == 100 and not any(i.startswith("Online diz") for i in json.loads(ok["issues"]))
    assert title["title"] == "Música 1" and title["confidence"] == 90 and title["online_status"] == "found"
    assert "Online diz: título “Outra Coisa” (pelo ID do MusicBrainz)" in json.loads(title["issues"])
    assert track["tracknumber"] == "3" and track["confidence"] == 90
    assert "Online diz: faixa 9 (pelo ID do MusicBrainz)" in json.loads(track["issues"])
    assert "Confirmado pelo ID do MusicBrainz" in json.loads(track["issues"])


def test_mbid_duration_mismatch_falls_back(lib, monkeypatch):
    build, calls = lib
    runner, scan = build(2)
    monkeypatch.setattr(online, "_mb_get", serve(full_release(2, length=300000)))
    i = runner.start_identify(scan, scope="missing", fast=True); runner.wait(i, 30)
    assert runner.get(i)["status"] == "completed"
    assert sorted(f for f, _ in calls["find"]) == [1, 2]  # pesquisa pelo nome
    assert all(p["online_status"] == "notfound" and p["source"] == "local" for p in _props(runner))


def test_mbid_404_falls_back(lib, monkeypatch):
    build, calls = lib
    runner, scan = build(2)

    def fake(path, params):
        calls["mb"].append(path)
        if path == "recording":
            return {"recordings": []}
        raise _404()
    monkeypatch.setattr(online, "_mb_get", fake)
    i = runner.start_identify(scan, scope="missing", fast=True); runner.wait(i, 30)
    assert runner.get(i)["status"] == "completed"
    # busca em lote, consulta direta das que faltaram, depois o álbum gravado na música (uma vez)
    mbc = calls["mb"]
    assert (mbc[0], sorted(mbc[1:3]), mbc[3:]) == ("recording", ["recording/rec-0", "recording/rec-1"],
                                                     ["release/rel-1"])
    assert sorted(f for f, _ in calls["find"]) == [1, 2]
    assert all(p["online_status"] == "notfound" for p in _props(runner))


def test_mbid_release_only_one_lookup_per_album(lib, monkeypatch):
    """Sem a gravação, só com o álbum: aí sim um pedido do lançamento (pelo número da faixa)."""
    build, calls = lib
    runner, scan = build(3, recording=False)
    monkeypatch.setattr(online, "_mb_get", serve(full_release(3), calls["mb"]))
    i = runner.start_identify(scan, scope="missing", fast=True); runner.wait(i, 30)
    assert runner.get(i)["status"] == "completed"
    assert calls["mb"] == ["release/rel-1"] and calls["find"] == []
    ps = _props(runner)
    assert all(p["confidence"] == 100 and p["label"] == "Selo" for p in ps)
    assert {p["title"]: p["mb_recording"] for p in ps}["Música 2"] == "rec-2"


def test_mbid_recording_only(lib, monkeypatch):
    build, calls = lib
    runner, scan = build(2, release=False)
    other = {"id": "rel-x", "title": "Coletânea", "date": "1999", "status": "Official",
             "release-group": {"id": "rg-x", "primary-type": "Album", "secondary-types": ["Compilation"]},
             "media": [{"position": 1, "track-count": 20, "track": [{"number": "7", "position": 7}]}]}

    def right(i):
        return {"id": "rel-1", "title": "Disco", "date": "2001", "status": "Official",
                "release-group": {"id": "rg-1", "primary-type": "Album", "secondary-types": []},
                "media": [{"position": 1, "track-count": 12, "track": [{"number": str(i + 1), "position": i + 1}]}]}

    def fake(path, params):
        calls["mb"].append(path)
        assert path == "recording"
        return {"recordings": [{"id": f"rec-{i}", "title": f"Música {i}", "length": 1000, "artist-credit": AC,
                                "releases": [other, right(i)]} for i in range(2)]}
    monkeypatch.setattr(online, "_mb_get", fake)
    i = runner.start_identify(scan, scope="missing", fast=True); runner.wait(i, 30)
    assert runner.get(i)["status"] == "completed"
    assert calls["mb"] == ["recording"] and calls["find"] == []
    for p in _props(runner):
        assert p["mb_release"] == "rel-1" and p["confidence"] == 100 and p["tracknumber"] in ("1", "2")
        assert int(p["tracknumber"]) == int(p["title"][-1]) + 1


def test_generic_title_skips_name_search(lib, tmp_path, monkeypatch):
    build, calls = lib
    p = tmp_path / "g.db"
    c = db.connect(p); db.migrate(c); c.close()
    runner = JobRunner(p)
    make_wav(tmp_path / "g" / "a" / "faixa_001.wav")
    make_wav(tmp_path / "g" / "a" / "Track-02.wav")
    make_wav(tmp_path / "g" / "b" / "Banda - Música Boa.wav")
    j = runner.start_scan([tmp_path / "g"]); runner.wait(j, 20)
    c = db.connect(p)
    titles = {r["title"]: r["artist"] for r in c.execute("SELECT title, artist FROM proposals")}
    c.close()
    assert titles.get("faixa 001", "x") is None, titles
    i = runner.start_identify(j, scope="missing", fast=True); runner.wait(i, 30)
    assert runner.get(i)["status"] == "completed"
    c = db.connect(p)
    seen = {r["title"] for r in c.execute("SELECT title FROM proposals WHERE file_id IN (%s)"
                                          % ",".join(str(f) for f, _ in calls["find"]))}
    status = {r["title"]: r["online_status"] for r in c.execute("SELECT title, online_status FROM proposals")}
    c.close()
    assert seen == {"Música Boa"}
    assert status["faixa 001"] is None and status["Track-02"] is None and status["Música Boa"] == "notfound"


# ---------- gravação ----------
def test_write_tags_roundtrip_mbids(tmp_path):
    for p in (make_flac(tmp_path / "a.flac", 1, {"title": "A"}), make_mp3(tmp_path / "a.mp3")):
        backup = organize.backup_tags(p)
        assert organize.write_tags(p, {"title": "A", **IDS}) is None
        r = tags.read_tags(p)
        assert {k: r.extras[k] for k in tags.MBID_KEYS} == IDS, p
        if p.suffix == ".mp3":
            raw = ID3(str(p))
            assert raw["UFID:http://musicbrainz.org"].data == b"rec-0"
            assert str(raw["TXXX:MusicBrainz Album Id"]) == "rel-1"
        else:
            assert FLAC(str(p))["musicbrainz_trackid"] == ["rec-0"]
        organize.restore_tags(p, {}, backup)  # Desfazer: tira os IDs que não existiam
        r = tags.read_tags(p)
        assert all(r.extras[k] is None for k in tags.MBID_KEYS), p


# ---------- bibliotecas analisadas antes da v1.2 ----------
def test_old_library_gets_mbids_once(tmp_path, monkeypatch):
    from mlo import scanner
    # a leitura do som/qualidade que roda sozinha depois da análise gravaria cutoff/quality em paralelo
    monkeypatch.setattr(JobRunner, "_auto_sound", lambda self, j: None)
    p = tmp_path / "j.db"
    c = db.connect(p); db.migrate(c); c.close()
    runner = JobRunner(p)
    w = make_wav(tmp_path / "m" / "01 - A.wav", tags={"title": "A", "artist": "Banda"})
    a = WAVE(str(w))
    id3_mbids(a.tags)
    a.save()
    make_wav(tmp_path / "m" / "02 - B.wav", tags={"title": "B", "artist": "Banda"})  # sem IDs
    j = runner.start_scan([tmp_path / "m"]); runner.wait(j, 20)
    c = db.connect(p)  # como antes da v1.2: IDs vazios e nunca lidos
    c.execute("UPDATE files SET mbids_read=0, cutoff=123, quality='[]'")
    for t in ("tags_original", "proposals"):
        c.execute(f"UPDATE {t} SET " + ", ".join(f"{k}=NULL" for k in tags.MBID_KEYS))
    c.commit()
    mtimes = dict(c.execute("SELECT path, mtime FROM files").fetchall())
    c.close()
    opened = []
    real = scanner.read_mbids_file
    monkeypatch.setattr(scanner, "read_mbids_file", lambda path: opened.append(path.name) or real(path))
    monkeypatch.setattr(scanner, "read_tags", lambda path: pytest.fail("não deve reler as tags"))
    j2 = runner.start_scan([tmp_path / "m"]); runner.wait(j2, 20)
    assert runner.get(j2)["status"] == "completed"
    assert sorted(opened) == ["01 - A.wav", "02 - B.wav"]
    c = db.connect(p)
    rows = {Path(r["path"]).name: dict(r) for r in c.execute(
        "SELECT f.path, f.mtime, f.cutoff, f.quality, f.mbids_read, t.mb_recording t_rec, p.mb_release p_rel "
        "FROM files f JOIN tags_original t ON t.file_id=f.id JOIN proposals p ON p.file_id=f.id")}
    c.close()
    assert rows["01 - A.wav"]["t_rec"] == "rec-0" and rows["01 - A.wav"]["p_rel"] == "rel-1"
    assert rows["02 - B.wav"]["t_rec"] is None and rows["02 - B.wav"]["mbids_read"] == 1
    assert all(r["cutoff"] == 123 and r["quality"] == "[]" for r in rows.values())  # nada foi apagado
    assert {str(tmp_path / "m" / n): r["mtime"] for n, r in rows.items()} == \
        {str(Path(k)): v for k, v in mtimes.items()}
    opened.clear()
    j3 = runner.start_scan([tmp_path / "m"]); runner.wait(j3, 20)
    assert runner.get(j3)["status"] == "completed" and opened == []  # não relê toda vez


def test_backfill_keeps_edited_and_existing(conn, tmp_path):
    from mlo.scanner import scan_file
    from tests.test_v11 import _job
    w = make_wav(tmp_path / "m" / "01 - T.wav", tags={"title": "T", "artist": "A"})
    a = WAVE(str(w))
    id3_mbids(a.tags)
    a.save()
    scan_file(conn, w, None)
    _job(conn)
    conn.execute("UPDATE files SET mbids_read=0")
    conn.execute("UPDATE tags_original SET mb_recording=NULL, mb_release='meu'")
    conn.execute("UPDATE proposals SET mb_recording=NULL, edited=1")
    conn.commit()
    assert scan_file(conn, w, 1) == "skipped"
    o = dict(conn.execute("SELECT * FROM tags_original").fetchone())
    p = dict(conn.execute("SELECT * FROM proposals").fetchone())
    assert o["mb_recording"] == "rec-0" and o["mb_release"] == "meu"  # só preenche o vazio
    assert p["mb_recording"] is None  # editada pelo usuário: intocada
