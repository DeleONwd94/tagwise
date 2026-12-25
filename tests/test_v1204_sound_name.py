"""1.2.0.4 proposta B: rip do YouTube (artista = canal/selo) não achado online; o som (AcoustID) diz quem é
e o título bate: pesquisa de novo com o nome que o som deu (as regras de certeza continuam as mesmas)."""
import json

import pytest

from mlo import auto, db, fingerprint, online
from mlo.jobs import JobRunner
from tests.conftest import make_wav
from tests.test_v12_mb import _fakes


@pytest.fixture
def make(tmp_path):
    def go(artist, title):
        p = tmp_path / "j.db"
        c = db.connect(p); db.migrate(c); c.close()
        runner = JobRunner(p)
        make_wav(tmp_path / "m" / "faixa.wav", 1, {"artist": artist, "title": title})
        j = runner.start_scan([tmp_path / "m"]); runner.wait(j, 10)
        for job in runner.list_jobs(100):
            runner.wait(job["id"], 20)
        c = db.connect(p)
        with c:
            c.execute("UPDATE proposals SET online_status='notfound', source='local'")
        c.close()
        return runner, j
    return go


def _sound_says(monkeypatch, artist, title):
    _fakes(monkeypatch)
    hit = {"source": "acoustid", "id": "rec-9", "title": title, "artist": artist, "duration": 228,
           "score": 0.95, "sources": 30, "link": "https://acoustid.org/track/y"}
    monkeypatch.setattr(fingerprint, "lookup_many", lambda items, key=None: [dict(hit) for _ in items])


def _searched(monkeypatch, answer):
    asked = []

    def fm(prop, dur, fast=False):
        asked.append((prop.get("artist"), prop.get("title")))
        return answer(prop) if callable(answer) else answer
    monkeypatch.setattr(online, "find_match", fm)
    return asked


def _prop(runner):
    c = db.connect(runner.db_path)
    try:
        return dict(c.execute("SELECT * FROM proposals").fetchone())
    finally:
        c.close()


def _fp(runner, scan):
    j = runner.start_simple("fingerprint", scan); runner.wait(j, 20)
    assert runner.get(j)["status"] == "completed", runner.get(j)
    return j


def test_channel_as_artist_searches_again_with_sound_name(make, monkeypatch):
    runner, scan = make("Release", "Smalltown Boy")
    _sound_says(monkeypatch, "Bronski Beat", "Smalltown Boy")
    asked = _searched(monkeypatch, lambda p: ("deezer", {"artist": p["artist"], "title": p["title"],
                                                         "album": "The Age of Consent", "sound": "ok"}, []))
    _fp(runner, scan)
    assert asked == [("Bronski Beat", "Smalltown Boy")]
    p = _prop(runner)
    assert p["artist"] == "Bronski Beat" and p["album"] == "The Age of Consent" and p["source"] == "deezer"
    assert p["online_status"] == "found"
    assert not any(i.startswith("Pelo som") for i in json.loads(p["issues"])), p["issues"]
    assert auto.is_safe(p)


def test_title_with_artist_prefix_counts_as_same_title(make, monkeypatch):
    runner, scan = make("Fueled By Ramen", "twenty one pilots: Stressed Out")
    _sound_says(monkeypatch, "twenty one pilots", "Stressed Out")
    asked = _searched(monkeypatch, None)
    _fp(runner, scan)
    assert asked == [("twenty one pilots", "Stressed Out")]


def test_different_title_only_notes_once(make, monkeypatch):
    runner, scan = make("Luzes", "Plebe Rude")
    _sound_says(monkeypatch, "Plebe Rude", "Luzes")
    asked = _searched(monkeypatch, None)
    _fp(runner, scan)
    _fp(runner, scan)
    assert asked == []
    notes = [i for i in json.loads(_prop(runner)["issues"]) if i.startswith("Pelo som")]
    assert notes == ["Pelo som (AcoustID) parece: Plebe Rude – Luzes"]


def test_search_again_not_found_keeps_note(make, monkeypatch):
    runner, scan = make("Release", "Fade Away")
    _sound_says(monkeypatch, "Oasis", "Fade Away")
    _searched(monkeypatch, None)
    _fp(runner, scan)
    p = _prop(runner)
    assert p["artist"] == "Release" and p["online_status"] == "notfound"
    assert "Pelo som (AcoustID) parece: Oasis – Fade Away" in json.loads(p["issues"])
    assert not auto.is_safe(p)


def test_found_online_before_is_not_searched_again(make, monkeypatch):
    runner, scan = make("Release", "Smalltown Boy")
    c = db.connect(runner.db_path)
    with c:
        c.execute("UPDATE proposals SET online_status='found', source='deezer'")
    c.close()
    _sound_says(monkeypatch, "Bronski Beat", "Smalltown Boy")
    asked = _searched(monkeypatch, None)
    _fp(runner, scan)
    assert asked == []


@pytest.mark.parametrize("title,ok", [
    ("Smalltown Boy", True),
    ("smalltown boy", True),
    ("Bronski Beat - Smalltown Boy", True),
    ("Bronski Beat: Smalltown Boy", True),
    ("Smalltown Boy (Live)", False),        # outra gravação: não
    ("Outro Artista - Smalltown Boy", False),
    ("Luzes", False),
    ("", False),
])
def test_same_title_by_sound(title, ok):
    assert online.same_title_by_sound(title, {"artist": "Bronski Beat", "title": "Smalltown Boy"}) is ok


def test_old_repeated_notes_are_collapsed(make, monkeypatch):
    runner, scan = make("Luzes", "Plebe Rude")
    note = "Pelo som (AcoustID) parece: Plebe Rude – Luzes"
    c = db.connect(runner.db_path)
    with c:  # gravado assim pelas versões antigas (uma nota a cada rodada)
        c.execute("UPDATE proposals SET issues=?", (json.dumps(["Sem álbum", note, note, note], ensure_ascii=False),))
    c.close()
    _sound_says(monkeypatch, "Plebe Rude", "Luzes")
    _searched(monkeypatch, None)
    _fp(runner, scan)
    assert json.loads(_prop(runner)["issues"]) == ["Sem álbum", note]
