"""v1.1: paralelo com limite, tags extras, álbum inteiro, qualidade, fingerprint, letras, formato
personalizado e edição em lote."""
import json
import threading
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from mutagen.flac import FLAC

from mlo import albums, analyze, fingerprint, organize, perf, quality
from mlo.scanner import scan_file
from mlo.tags import read_tags
from mlo.web import create_app
from tests.conftest import make_wav


def make_flac(path: Path, seconds=6, tags=None, cutoff=None, sr=44100):
    path.parent.mkdir(parents=True, exist_ok=True)
    x = np.random.default_rng(1).standard_normal(int(sr * seconds)).astype("float32") * 0.2
    if cutoff:
        X = np.fft.rfft(x)
        X[np.fft.rfftfreq(len(x), 1 / sr) > cutoff] = 0
        x = np.fft.irfft(X, len(x)).astype("float32")
    sf.write(str(path), np.stack([x, x], axis=1), sr, subtype="PCM_16")
    if tags:
        f = FLAC(str(path))
        for k, v in tags.items():
            f[k] = v
        f.save()
    return path


def _job(conn, jid=1):
    conn.execute("INSERT OR IGNORE INTO jobs(id,kind,status,roots,created_at,updated_at) "
                 "VALUES(?,'scan','completed','[]','','')", (jid,))
    conn.execute("UPDATE files SET job_id=?", (jid,))
    conn.commit()
    analyze.analyze_job(conn, jid)
    return jid


# ---------- paralelo ----------
def test_pmap_runs_in_parallel_and_respects_stop():
    seen = []
    t = time.monotonic()
    out = list(perf.pmap(range(8), lambda i: time.sleep(0.2) or i * 2, 8))
    assert sorted(r for _, r, _ in out) == [i * 2 for i in range(8)]
    assert time.monotonic() - t < 1.0  # 8 × 0,2 s em paralelo, não 1,6 s
    stop = threading.Event()

    def work(i):
        seen.append(i)
        if i == 2:
            stop.set()
        time.sleep(0.05)
        return i
    list(perf.pmap(range(100), work, 2, gate=lambda: "stop" if stop.is_set() else "go"))
    assert len(seen) < 10  # parou de enviar


def test_pmap_reports_errors_per_item():
    out = {i: (r, e) for i, r, e in perf.pmap([1, 0, 2], lambda i: 10 // i, 3)}
    assert out[1][0] == 10 and isinstance(out[0][1], ZeroDivisionError) and out[2][0] == 5


def test_guard_holds_back_when_busy(monkeypatch):
    class Busy(perf.Guard):
        def busy(self):
            return True
    active, peak = [0], [0]
    lock = threading.Lock()

    def work(i):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.02)
        with lock:
            active[0] -= 1
    list(perf.pmap(range(20), work, 8, guard=Busy()))
    assert peak[0] <= 2  # computador ocupado: cai para ~1 por vez


# ---------- tags extras ----------
def test_extra_tags_read_and_write(tmp_path):
    p = make_flac(tmp_path / "a.flac", 2, {"title": "A", "artist": "Ana", "tracknumber": "3/12",
                                          "isrc": "BRXXX1", "label": "Som Livre", "composer": "Zé"})
    r = read_tags(p)
    assert r.tags["tracknumber"] == "3" and r.extras["tracktotal"] == "12"
    assert (r.extras["isrc"], r.extras["label"], r.extras["composer"]) == ("BRXXX1", "Som Livre", "Zé")
    assert r.info["samplerate"] == 44100 and r.info["bits"] == 16
    organize.write_tags(p, {"title": "A", "artist": "Ana", "tracknumber": "3", "tracktotal": "14",
                            "disctotal": "2", "releasetype": "album", "barcode": "789"})
    f = FLAC(str(p))
    assert f["tracktotal"] == ["14"] and f["disctotal"] == ["2"] and f["barcode"] == ["789"]


def test_extras_survive_analysis(conn, tmp_path):
    p = make_flac(tmp_path / "Ana" / "Disco" / "01 - A.flac", 2,
                  {"title": "A", "artist": "Ana", "album": "Disco", "tracknumber": "1/9", "isrc": "X1"})
    scan_file(conn, p, None)
    _job(conn)
    pr = conn.execute("SELECT * FROM proposals").fetchone()
    assert pr["tracktotal"] == "9" and pr["isrc"] == "X1" and pr["tracknumber"] == "1"
    f = conn.execute("SELECT samplerate, bits, channels FROM files").fetchone()
    assert tuple(f) == (44100, 16, 2)


# ---------- formato personalizado ----------
def test_custom_pattern():
    assert organize.check_pattern("{albumartist}/{album}/{track} - {title}") is None
    assert organize.check_pattern("{albumartist}/{album}") == "o formato precisa ter {title}"
    assert "desconhecido" in organize.check_pattern("{banda}/{title}")
    assert organize.check_pattern("../{title}")
    organize.set_custom("{genre}/{albumartist}/{year} - {album}/{disc}-{track} {title}")
    try:
        p = {"artist": "Ana", "albumartist": "Ana", "album": "Disco", "title": "Canção", "tracknumber": "3",
             "genre": "MPB", "date": None, "discnumber": None}
        assert organize.dest_for(p, "custom") == "MPB/Ana/Disco/03 Canção"
        p.update(date="2014", discnumber="2")
        assert organize.dest_for(p, "custom") == "MPB/Ana/2014 - Disco/2-03 Canção"
    finally:
        organize.set_custom(None)
    assert organize.CUSTOM[0] == organize.DEFAULT_CUSTOM


# ---------- álbum inteiro ----------
def test_album_match_and_apply(conn, tmp_path):
    for i, t in ((1, "Hells Bells"), (2, "Shoot to Thrill (Live)"), (5, "Faixa Extra")):
        make_wav(tmp_path / "AC" / "BiB" / f"{i:02d} - {t}.wav", 2,
                 {"artist": "AC/DC", "album": "Back in Black", "title": t, "tracknumber": str(i)})
    for f in sorted((tmp_path / "AC" / "BiB").glob("*.wav")):
        scan_file(conn, f, None)
    jid = _job(conn)
    groups = albums.groups(conn, jid)
    assert len(groups) == 1
    akey, local = next(iter(groups.items()))
    tracks = [{"title": "Hells Bells", "duration": 2, "tracknumber": 1, "discnumber": 1, "isrc": "AU1", "link": None},
              {"title": "Shoot to Thrill", "duration": 2, "tracknumber": 2, "discnumber": 1, "isrc": None, "link": None},
              {"title": "Back in Black", "duration": 2, "tracknumber": 6, "discnumber": 1, "isrc": None, "link": "L"}]
    m = albums.match_tracks(local, tracks)
    assert len(m) == 2  # "(Live)" é ignorado no título; "Faixa Extra" não está na lista
    res = {"album": {"source": "deezer", "id": "9", "title": "Back In Black", "artist": "AC/DC", "date": "1980",
                     "label": "Albert", "cover": None, "link": None, "releasetype": "album"},
           "tracks": tracks, "matches": m}
    with conn:
        assert albums.apply(conn, jid, akey, local, res) == 2
    rows = {r["title"]: dict(r) for r in conn.execute("SELECT * FROM proposals")}
    hb = rows["Hells Bells"]
    assert (hb["album"], hb["date"], hb["tracktotal"], hb["isrc"], hb["label"]) == \
        ("Back In Black", "1980", "3", "AU1", "Albert")
    assert "Álbum identificado no Deezer (2 de 3 faixas)" in hb["issues"]
    assert "Fora da lista" in rows["Faixa Extra"]["issues"]
    a = conn.execute("SELECT * FROM albums").fetchone()
    assert (a["matched"], a["nb_tracks"]) == (2, 3) and json.loads(a["missing"])[0]["title"] == "Back in Black"


def test_buy_links():
    names = [n for n, _ in albums.buy_links("Ana", "Canção")]
    assert names == ["Qobuz", "Bandcamp", "Apple Music", "Amazon"]


# ---------- qualidade ----------
def test_quality_detects_transcode_not_real(tmp_path):
    real = make_flac(tmp_path / "real.flac", 15)
    fake = make_flac(tmp_path / "fake.flac", 15, cutoff=16000)
    assert quality.check(real, ".flac")[0] == []
    iss, cut, info = quality.check(fake, ".flac")
    assert cut and 15500 <= cut <= 16800 and "convertido de MP3" in iss[0]
    assert info["samplerate"] == 44100


def test_quality_low_bitrate_and_mono():
    iss, _, _ = quality.check(Path("x.mp3"), ".mp3", {"bitrate": 128, "samplerate": 22050, "channels": 1})
    assert iss == ["Qualidade baixa (128 kbps)", "Taxa de amostragem baixa (22.05 kHz)", "Gravação mono"]


@pytest.mark.skipif(not fingerprint.fpcalc_path(), reason="fpcalc não disponível")
def test_fingerprint_compute(tmp_path):
    p = make_flac(tmp_path / "a.flac", 12)
    dur, fp = fingerprint.compute(p)
    assert 11 < dur < 13 and len(fp) > 20
    assert fingerprint.decodes(p) is True
    bad = tmp_path / "bad.flac"
    bad.write_bytes(b"fLaC" + b"\x00" * 5000)
    assert fingerprint.decodes(bad) is False


# ---------- letras + edição em lote + telas ----------
def _scan(c, folder):
    r = c.post("/scan", data={"roots": str(folder)}, follow_redirects=False)
    jid = int(r.headers["location"].rsplit("/", 1)[1])
    c.app.state.runner.wait(jid, 20)
    return jid


def test_lyrics_created_on_organize_and_undo(tmp_path):
    make_wav(tmp_path / "M" / "x.wav", 2, {"artist": "Ana", "album": "Disco", "title": "Canção", "tracknumber": "1"})
    with TestClient(create_app(tmp_path / "data")) as c:
        jid = _scan(c, tmp_path / "M")
        k = c.app.state.runner._conn()
        k.execute("UPDATE proposals SET lyrics='[00:01.00] la la'"); k.commit(); k.close()
        page = c.get(f"/organize?job={jid}&dest={tmp_path / 'Out'}&preview=1&write_tags=1&lyrics=1").text
        assert "1</b> letras" in page or "1 letras" in page
        r = c.post("/organize", data={"job": jid, "dest": str(tmp_path / "Out"), "pattern": "artist_album",
                                      "mode": "copy", "write_tags": "1", "lyrics": "1"}, follow_redirects=False)
        oid = int(r.headers["location"].rsplit("/", 1)[1])
        c.app.state.runner.wait(oid, 20)
        lrc = tmp_path / "Out" / "Ana" / "Disco" / "01 - Canção.lrc"
        assert lrc.read_text(encoding="utf-8") == "[00:01.00] la la"
        r = c.post(f"/jobs/{oid}/undo", follow_redirects=False)
        c.app.state.runner.wait(int(r.headers["location"].rsplit("/", 1)[1]), 20)
        assert not lrc.exists()


def test_bulk_edit_and_pages(tmp_path):
    for n in ("a", "b", "c"):
        make_wav(tmp_path / "M" / f"{n}.wav", 1, {"artist": "Ana", "title": n.upper()})
    with TestClient(create_app(tmp_path / "data")) as c:
        jid = _scan(c, tmp_path / "M")
        k = c.app.state.runner._conn()
        ids = [r[0] for r in k.execute("SELECT id FROM files ORDER BY path")]
        c.post(f"/review/{jid}/bulk", data={"ids": [str(ids[0]), str(ids[1])], "album": "Coletânea", "genre": ""})
        rows = {r["title"]: dict(r) for r in k.execute("SELECT * FROM proposals")}
        k.close()
        assert rows["A"]["album"] == rows["B"]["album"] == "Coletânea" and rows["A"]["edited"] == 1
        assert rows["C"]["album"] != "Coletânea" and rows["A"]["genre"] is None
        page = c.get(f"/review?job={jid}").text
        assert "Mais análises" in page and 'form="bulk"' in page and "WAV" in page
        assert c.get(f"/review?job={jid}&filter=quality").status_code == 200
        assert "Identificar álbuns" in c.get(f"/albums?job={jid}").text
        r = c.post(f"/review/{jid}/run/fingerprint", follow_redirects=False)
        assert r.status_code == 400  # sem chave do AcoustID
        r = c.post(f"/review/{jid}/run/quality", follow_redirects=False)
        qid = int(r.headers["location"].rsplit("/", 1)[1])
        c.app.state.runner.wait(qid, 20)
        assert c.app.state.runner.get(qid)["status"] == "completed"
        c.post("/settings", data={"custom_pattern": "{album}"})
        assert "não foi salvo" in c.get("/settings?perr=x").text
