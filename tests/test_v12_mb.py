"""v1.2: pelo som, escolhe o álbum de estúdio original no MusicBrainz e mantém o mesmo álbum na pasta."""
import json

import pytest

from mlo import db, fingerprint, mb, online
from mlo.jobs import JobRunner
from tests.conftest import make_wav

AC = [{"name": "Adele", "joinphrase": "", "artist": {"id": "art-adele", "name": "Adele"}}]


def rel(id, title, date, ptype="Album", sec=(), status="Official", rg=None, pos=3, count=11, disc=1):
    r = {"id": id, "title": title, "status": status, "country": "GB",
         "release-group": {"id": rg or "rg-" + id, "primary-type": ptype, "secondary-types": list(sec)},
         "track-count": count,
         "media": [{"position": disc, "format": "CD", "track-count": count, "track-offset": pos - 1,
                    "track": [{"number": str(pos), "position": pos, "title": "Rolling in the Deep", "length": 228000}]}]}
    if date:
        r["date"] = date
    if status is None:
        del r["status"]
    return r


def adele(*releases):
    return {"id": "rec-1", "title": "Rolling in the Deep", "length": 228000, "artist-credit": AC,
            "releases": list(releases)}


LIVE = rel("r-live", "2011-04-08 - Paradiso FM, Amsterdam", "2011-04-08", sec=["Live"], status="Bootleg")
COMP = rel("r-comp", "Virgin Radio Hits, Vol. 2", "2012", sec=["Compilation"])
STUDIO = rel("r-21", "21", "2011-01-24", rg="rg-21", pos=1)
SINGLE = rel("r-single", "Rolling in the Deep", "2010-11-29", ptype="Single", pos=1, count=2)


def test_pick_release_studio_over_live_and_compilation():
    assert mb.pick_release(adele(LIVE, COMP, SINGLE, STUDIO))["id"] == "r-21"


def test_pick_release_keeps_file_album():
    older = rel("r-old", "Other Album", "2008")
    assert mb.pick_release(adele(older, STUDIO))["id"] == "r-old"
    assert mb.pick_release(adele(older, STUDIO), prefer_album="21")["id"] == "r-21"
    assert mb.pick_release(adele(older, STUDIO), prefer_rg="rg-21")["id"] == "r-21"


def test_pick_release_without_official_allows_any():
    assert mb.pick_release(adele(rel("r-x", "X", "2011", status=None)))["id"] == "r-x"
    assert mb.pick_release(adele()) is None


def test_details_track_and_disc():
    r = rel("r-21", "21", "2011", rg="rg-21", pos=3, count=11)
    full = {"id": "r-21", "title": "21", "date": "2011", "barcode": "634904052126",
            "label-info": [{"label": {"name": "XL Recordings"}}], "artist-credit": AC,
            "release-group": r["release-group"],
            "media": [{"position": 1, "track-count": 11, "tracks": [
                {"number": "3", "position": 3, "length": 228000,
                 "recording": {"id": "rec-1", "isrcs": ["GBBKS1000335"]}}]}]}
    d = mb.details(adele(r), r, full)
    assert d["title"] == "Rolling in the Deep" and d["artist"] == "Adele" and d["albumartist"] == "Adele"
    assert d["album"] == "21" and d["date"] == "2011"
    assert (d["tracknumber"], d["tracktotal"], d["discnumber"], d["disctotal"]) == ("3", "11", "1", "1")
    assert d["releasetype"] == "album" and d["label"] == "XL Recordings" and d["barcode"] == "634904052126"
    assert d["isrc"] == "GBBKS1000335"
    assert (d["mb_recording"], d["mb_release"], d["mb_releasegroup"], d["mb_artist"]) == \
        ("rec-1", "r-21", "rg-21", "art-adele")
    assert mb.details(adele(r), {**r, "date": "2011-03"})["date"] == "2011"
    assert mb.details(adele(r), {**r, "date": "2011-03-02"})["date"] == "2011-03-02"


def hit(fid_rgs, folder):
    return {"id": "x", "_folder": folder,
            "releasegroups": [{"id": g, "type": "Album", "secondarytypes": [], "title": g} for g in fid_rgs]}


def test_harmonize_same_folder():
    hits = {1: hit(["R", "A"], "/m/21"), 2: hit(["B", "R"], "/m/21"), 3: hit(["R", "C"], "/m/21"),
            4: hit(["Z"], "/m/outra")}
    out = mb.harmonize(hits)
    assert out == {1: "R", 2: "R", 3: "R"}


def test_harmonize_tie_prefers_studio_album():
    h1 = {"id": "x", "_folder": "/f", "releasegroups": [
        {"id": "C", "type": "Album", "secondarytypes": ["Compilation"], "title": "A Comp"},
        {"id": "S", "type": "Album", "secondarytypes": [], "title": "Studio"}]}
    out = mb.harmonize({1: h1, 2: dict(h1)})
    assert out == {1: "S", 2: "S"}


def test_mb_recordings_batches(monkeypatch):
    calls = []

    def fake(path, params):
        calls.append((path, params))
        ids = params["query"][len("rid:("):-1].split(" OR ")
        return {"recordings": [{"id": i, "title": "T" + i, "releases": []} for i in ids]}
    monkeypatch.setattr(online, "_mb_get", fake)
    ids = ["id%d" % i for i in range(60)]
    out = mb.recordings(ids)
    assert len(calls) == 3 and all(p == "recording" and q["limit"] == 100 for p, q in calls)
    assert set(out) == set(ids) and out["id59"]["title"] == "Tid59"


def test_mb_recordings_lookup_fallback(monkeypatch):
    import httpx
    calls = []

    def fake(path, params):
        calls.append((path, params))
        if path == "recording":
            return {"recordings": [{"id": "a", "title": "A", "releases": []}]}
        if path == "recording/gone":
            req = httpx.Request("GET", "http://x")
            raise httpx.HTTPStatusError("404", request=req, response=httpx.Response(404, request=req))
        assert path == "recording/old" and params["inc"] == "releases+release-groups+media+artist-credits"
        return {"id": "new", "title": "Unida", "releases": []}  # id redirecionada
    monkeypatch.setattr(online, "_mb_get", fake)
    out = mb.recordings(["a", "old", "gone"])
    assert set(out) == {"a", "old"} and out["old"]["title"] == "Unida"
    assert [p for p, _ in calls] == ["recording", "recording/old", "recording/gone"]


def test_release_cached_and_404(monkeypatch):
    import httpx
    mb._releases.clear()
    calls = []

    def fake(path, params):
        calls.append(path)
        if path == "release/nope":
            req = httpx.Request("GET", "http://x")
            raise httpx.HTTPStatusError("404", request=req, response=httpx.Response(404, request=req))
        return {"id": path.split("/")[1]}
    monkeypatch.setattr(online, "_mb_get", fake)
    assert mb.release("abc") == {"id": "abc"} and mb.release("abc") == {"id": "abc"}
    assert mb.release("nope") == {}
    assert calls == ["release/abc", "release/nope"]


# ---------- integração: _run_fingerprint ----------
@pytest.fixture
def scanned(tmp_path):
    p = tmp_path / "j.db"
    c = db.connect(p); db.migrate(c); c.close()
    runner = JobRunner(p)
    make_wav(tmp_path / "m" / "faixa.wav")  # sem tags
    j = runner.start_scan([tmp_path / "m"]); runner.wait(j, 10)
    return runner, j


def _fakes(monkeypatch, mb_fail=False):
    monkeypatch.setattr(fingerprint, "compute_all", lambda path: (228.0, "fp-" + path.name, b"\x01\x00\x00\x00"))
    hit_ = {"source": "acoustid", "id": "rec-1", "title": "Rolling in the Deep", "artist": "Adele",
            "album": "Virgin Radio Hits, Vol. 2", "albumartist": "Various Artists", "duration": 228,
            "score": 0.95, "sources": 30, "link": "https://acoustid.org/track/x",
            "releasegroups": [{"id": "rg-comp", "type": "Album", "secondarytypes": ["Compilation"],
                               "title": "Virgin Radio Hits, Vol. 2"},
                              {"id": "rg-21", "type": "Album", "secondarytypes": [], "title": "21"}]}
    batches = []

    def lookup_many(items, key=None):
        batches.append(items)
        return [dict(hit_) for _ in items]
    monkeypatch.setattr(fingerprint, "lookup_many", lookup_many)
    mb._releases.clear()

    def fake_mb(path, params):
        if mb_fail:
            raise RuntimeError("MusicBrainz fora do ar")
        assert path == "recording", path  # nenhum pedido por lançamento: a busca já diz faixa e disco
        return {"recordings": [adele(COMP, LIVE, rel("r-21", "21", "2011-01-24", rg="rg-21", pos=1))]}
    monkeypatch.setattr(online, "_mb_get", fake_mb)
    return batches


def _proposal(runner):
    c = db.connect(runner.db_path)
    try:
        return dict(c.execute("SELECT * FROM proposals").fetchone())
    finally:
        c.close()


def test_run_fingerprint_uses_studio_release(scanned, monkeypatch):
    runner, scan = scanned
    batches = _fakes(monkeypatch)
    j = runner.start_simple("fingerprint", scan); runner.wait(j, 20)
    job = runner.get(j)
    assert job["status"] == "completed", job
    assert job["message"] == "1 de 1 músicas reconhecidas pelo som"
    assert batches == [[(228.0, "fp-faixa.wav")]]
    p = _proposal(runner)
    assert (p["title"], p["artist"], p["album"]) == ("Rolling in the Deep", "Adele", "21")
    assert (p["tracknumber"], p["tracktotal"], p["discnumber"]) == ("1", "11", "1")
    assert p["date"] == "2011-01-24" and p["releasetype"] == "album" and p["source"] == "acoustid"
    assert p["label"] is None  # sem consultar o lançamento: gravadora fica para o “Completar”


def test_run_fingerprint_mb_failure_falls_back(scanned, monkeypatch):
    runner, scan = scanned
    _fakes(monkeypatch, mb_fail=True)
    j = runner.start_simple("fingerprint", scan); runner.wait(j, 20)
    assert runner.get(j)["status"] == "completed"
    p = _proposal(runner)
    assert (p["title"], p["artist"], p["album"]) == ("Rolling in the Deep", "Adele", "Virgin Radio Hits, Vol. 2")
    assert p["source"] == "acoustid" and not p["tracknumber"]
    assert json.loads(p["issues"])  # anotado como confirmado no AcoustID


def test_mb_phase_progress_and_pause(scanned, monkeypatch):
    """O progresso da fase do MusicBrainz chega ao total, e pausar ali para as consultas."""
    import threading
    import time
    runner, scan = scanned
    _fakes(monkeypatch)
    real = online._mb_get
    paused = {}

    def pausing(path, params):
        if path == "recording" and not paused:
            paused["at"] = time.monotonic()
            runner.pause(job[0])
            threading.Timer(0.5, lambda: runner.resume(job[0])).start()
        return real(path, params)
    monkeypatch.setattr(online, "_mb_get", pausing)
    steps = []
    orig = JobRunner._mb_details
    monkeypatch.setattr(JobRunner, "_mb_details", staticmethod(
        lambda rows, hits, step: orig(rows, hits, lambda n, t: steps.append((n, t)) or step(n, t))))
    job = [None]
    job[0] = runner.start_simple("fingerprint", scan)
    runner.wait(job[0], 20)
    assert runner.get(job[0])["status"] == "completed"
    assert steps[-1] == (1, 1)
    assert time.monotonic() - paused["at"] >= 0.45  # pausada: esperou antes de seguir
    assert _proposal(runner)["album"] == "21"


def test_fingerprint_mb_only_recording_search(tmp_path, monkeypatch):
    """30 músicas reconhecidas: 2 buscas de gravações (25 por pedido) e nenhuma consulta de lançamento."""
    p = tmp_path / "j.db"
    c = db.connect(p); db.migrate(c); c.close()
    runner = JobRunner(p)
    for i in range(30):
        make_wav(tmp_path / "m" / f"faixa{i}.wav")
    scan = runner.start_scan([tmp_path / "m"]); runner.wait(scan, 20)
    monkeypatch.setattr(fingerprint, "compute_all", lambda path: (228.0, "fp-" + path.stem, b"\x01\x00\x00\x00"))

    def lookup_many(items, key=None):
        return [{"source": "acoustid", "id": "rec-" + fp[len("fp-faixa"):], "title": "T" + fp, "artist": "Adele",
                 "duration": 228, "score": 0.9, "sources": 5, "releasegroups": []} for _, fp in items]
    monkeypatch.setattr(fingerprint, "lookup_many", lookup_many)
    mb._releases.clear()
    calls = []

    def fake(path, params):
        calls.append(path)
        ids = params["query"][len("rid:("):-1].split(" OR ")
        return {"recordings": [dict(adele(rel("r-21", "21", "2011-01-24", rg="rg-21", pos=int(i[4:]) + 1)),
                                    id=i) for i in ids]}
    monkeypatch.setattr(online, "_mb_get", fake)
    j = runner.start_simple("fingerprint", scan); runner.wait(j, 30)
    assert runner.get(j)["status"] == "completed"
    assert calls == ["recording", "recording"]
    c = db.connect(p)
    rows = [dict(r) for r in c.execute("SELECT * FROM proposals")]
    c.close()
    assert len(rows) == 30 and all(r["album"] == "21" and r["tracktotal"] == "11" for r in rows)
    assert {r["mb_recording"]: r["tracknumber"] for r in rows}["rec-7"] == "8"


def test_details_from_search_only():
    r = rel("r-21", "21", "2011-01-24", rg="rg-21", pos=3, count=11, disc=2)
    d = mb.details(dict(adele(r), isrcs=["GBX"]), r)
    assert (d["tracknumber"], d["tracktotal"], d["discnumber"], d["disctotal"]) == ("3", "11", "2", None)
    assert (d["date"], d["releasetype"], d["isrc"], d["label"], d["barcode"]) == ("2011-01-24", "album", "GBX", None, None)
    r["media"][0].pop("track-count")
    assert mb.details(adele(r), r)["tracktotal"] == "11"  # um disco só: o total do lançamento


def test_vinyl_side_number_becomes_position():
    """No vinil o "number" é o lado ("B2"): a tag recebe a posição (6), nunca "B2"."""
    r = rel("r-lp", "Natty Dread", "1974", pos=6, count=9)
    r["media"][0].update(format='12" Vinyl')
    r["media"][0]["track"][0]["number"] = "B2"
    assert mb.details(adele(r), r)["tracknumber"] == "6"
    del r["media"][0]["track"][0]["position"]  # a busca às vezes só traz o track-offset
    assert mb.details(adele(r), r)["tracknumber"] == "6"
    del r["media"][0]["track-offset"]
    assert mb.details(adele(r), r)["tracknumber"] is None
    full = {"id": "r-lp", "media": [{"position": 1, "format": '12" Vinyl', "track-count": 9, "tracks": [
        {"number": "B2", "position": 6, "recording": {"id": "rec-1"}}]}]}
    assert mb.details(adele(r), r, full)["tracknumber"] == "6"
