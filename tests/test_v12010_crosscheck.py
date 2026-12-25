"""v1.2.0.10: mesmo som com nomes diferentes, cache do MusicBrainz e falha que perde só o lote."""
import json

import numpy as np
import pytest

from mlo import auto, crosscheck, db, mb, online, quality
from mlo.jobs import JobRunner

RNG = np.random.default_rng(7)
SONG = RNG.integers(0, 2**32, 1600, dtype=np.uint32)
OTHER = RNG.integers(0, 2**32, 1600, dtype=np.uint32)


def noisy(x, start=0):
    """A mesma gravação noutro arquivo: 10% dos itens com 1 bit trocado e um pouco de silêncio na frente."""
    y = x.copy()
    y[::10] ^= 1
    return np.concatenate([RNG.integers(0, 2**32, start, dtype=np.uint32), y]) if start else y


def row(path, artist, title):
    return {"path": path, "artist": artist, "albumartist": artist, "title": title}


def test_same_sound_aligned_and_album_file_ignored():
    prints = {1: SONG, 2: noisy(SONG, 9), 3: OTHER, 4: np.concatenate([SONG, OTHER, OTHER])}
    assert {frozenset(p) for p in crosscheck.same_sound(prints)} == {frozenset((1, 2))}
    assert crosscheck.same_sound(prints, {3}) == []
    assert len(crosscheck.same_sound(prints, {2})) == 1


@pytest.mark.parametrize("a,b,same", [
    (("Hungria", "Lobo Guará"), ("Amatria", "Lobo"), False),
    (("U2", "American Obituary"), ("U2", "U2 - American Obituary"), True),
    (("JAŸ-Z", "Empire State (Live)"), ("JAY-Z & Alicia Keys", "Empire State"), True),
    (("Adele", "Hello"), ("Adele", "Skyfall"), False),
    (("Adele", None), ("Adele", "Skyfall"), True)])
def test_same_name(a, b, same):
    assert crosscheck.same_name(row("x/1", *a), row("y/1", *b)) is same


def test_minority_is_the_suspect():
    rows = {1: row("a/1", "Banda B", "Suíte"), 2: row("b/1", "Tarraxinha", "Farra"), 3: row("c/1", "Tarraxinha", "Farra")}
    assert set(crosscheck.suspects(rows, [(1, 2), (1, 3), (2, 3)])) == {1}
    assert set(crosscheck.suspects(rows, [(1, 2)])) == {1, 2}


@pytest.fixture
def lib(tmp_path):
    p = tmp_path / "t.db"
    c = db.connect(p)
    db.migrate(c)
    c.execute("INSERT INTO jobs(id,kind,status,roots,created_at,updated_at) VALUES(1,'scan','completed','[]','','')")
    for i, (snd, artist, title) in enumerate([(SONG, "Banda B", "Suíte"), (noisy(SONG), "Tarraxinha", "Farra"),
                                              (OTHER, "Adele", "Hello")], 1):
        c.execute("INSERT INTO files(id,path,job_id,sound,duration) VALUES(?,?,1,?,200)", (i, f"/m/{i}/a.mp3", snd.tobytes()))
        c.execute("INSERT INTO proposals(file_id,title,artist,albumartist,mb_recording,confidence) VALUES(?,?,?,?,?,100)",
                  (i, title, artist, artist, f"rec-{i}"))
    c.commit()
    yield JobRunner(p), c
    c.close()


def prop(c, i):
    return dict(c.execute("SELECT * FROM proposals WHERE file_id=?", (i,)).fetchone())


def test_flags_lower_confidence_and_clear_when_fixed(lib):
    r, c = lib
    assert r._crosscheck(c, 1) == 2
    a = prop(c, 1)
    assert json.loads(a["issues"]) == ["Mesmo som de: Tarraxinha – Farra"] and a["confidence"] == 60
    assert not auto.is_safe({**a, "confidence": 100, "source": "deezer", "issues": json.dumps(
        json.loads(a["issues"]) + ["Confirmado pelo ID do MusicBrainz"])})
    assert prop(c, 3)["confidence"] == 100
    assert r._crosscheck(c, 1) == 2 and len(json.loads(prop(c, 1)["issues"])) == 1  # não repete o aviso
    c.execute("UPDATE proposals SET title='Farra', artist='Tarraxinha', albumartist='Tarraxinha' WHERE file_id=1")
    assert r._crosscheck(c, 1) == 0 and json.loads(prop(c, 2)["issues"]) == []


def test_id_does_not_confirm_a_suspect(lib, monkeypatch):
    r, c = lib
    r._crosscheck(c, 1)
    asked = []
    monkeypatch.setattr(mb, "by_mbid", lambda rows, step=None: asked.extend(x["file_id"] for x in rows) or {})
    monkeypatch.setattr(online, "reachable", lambda: True)
    ok = {"title": "Farra", "artist": "Tarraxinha", "sound": "ok"}

    def find(p, dur, fast=False):
        if p["file_id"] == 2:
            return "deezer", ok, []
        return ("deezer", {"title": "Suíte", "artist": "Banda B", "sound": "none"}, ["itunes"]) if p["file_id"] == 1 else None
    monkeypatch.setattr(online, "find_match", find)
    r.wait(r.start_identify(1, only_issues=False), 30)
    assert asked == [3]
    a, b = prop(c, 1), prop(c, 2)
    assert a["online_status"] == "unsure" and a["confidence"] == 60
    assert b["online_status"] == "found" and b["confidence"] == 100 and "Mesmo som" not in b["issues"]


def rec(i):
    return {"id": i, "title": i, "releases": [{"id": "rel", "title": "A", "media": [{"position": 1, "track": [
        {"position": 1, "title": i}]}]}]}


def test_musicbrainz_cache_and_batch_isolation(tmp_path, monkeypatch):
    calls = []

    def get(path, params):
        calls.append(params["query"])
        if "id-30 " in params["query"]:
            raise online.SourceBusy("limite")
        return {"recordings": [rec(i) for i in params["query"][5:-1].split(" OR ")]}
    monkeypatch.setattr(online, "_mb_get", get)
    monkeypatch.setattr(online, "retrying", lambda fn, waits=(): fn())
    rows = [{"file_id": n, "mb_recording": f"id-{n}", "duration": None} for n in range(75)]
    mb.use_cache(tmp_path / "mb.db")
    try:
        assert len(mb.by_mbid(rows)) == 50  # só o lote que falhou ficou de fora
        monkeypatch.setattr(online, "_mb_get", lambda *a: pytest.fail("devia vir do disco"))
        assert len(mb.by_mbid(rows[:25] + rows[50:])) == 50
    finally:
        mb._cache["path"] = None


def test_aac_128_is_not_low_quality(tmp_path):
    info = {"bitrate": 128, "samplerate": 44100, "channels": 2}
    assert quality.check(tmp_path / "a.m4a", ".m4a", info)[0] == []
    assert quality.check(tmp_path / "a.mp3", ".mp3", info)[0] == ["Qualidade baixa (128 kbps)"]
