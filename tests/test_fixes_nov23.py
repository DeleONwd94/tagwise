"""Correções do teste de 2026-11-23."""
import os

from mutagen.flac import FLAC

from mlo import analyze, covers, online, organize
from mlo.jobs import JobRunner
from mlo import db
from mlo.scanner import scan_file
from mlo.tags import read_tags
from tests.test_v11 import _job, make_flac


def _t(title, artist="Ed", album="=", n="1"):
    return {"title": title, "artist": artist, "album": album, "tracknumber": n}


def test_symbol_albums_do_not_mix(conn, tmp_path):
    for folder, album, n in (("a", "=", 1), ("b", "÷", 2), ("c", "+−=÷× (Tour)", 3)):
        scan_file(conn, make_flac(tmp_path / folder / f"0{n} X.flac", 1, _t("X", album=album, n=str(n))), None)
    _job(conn)
    rows = conn.execute("SELECT album, dup_of FROM proposals ORDER BY file_id").fetchall()
    assert [r["album"] for r in rows] == ["=", "÷", "+−=÷× (Tour)"]
    assert all(r["dup_of"] is None for r in rows)


def test_symbol_albums_same_track_number_not_renumbered(conn, tmp_path):
    for folder, album in (("a", "="), ("b", "÷")):
        scan_file(conn, make_flac(tmp_path / folder / "01 X.flac", 1, _t("X", album=album)), None)
    _job(conn)
    plan = organize.build_plan(conn, 1, str(tmp_path / "out"), "artist_album")
    assert [p["status"] for p in plan] == ["ok", "ok"]


def test_song_key_guests():
    k = analyze.song_key
    assert k("Eminem ft. Dre", "X") == k("Eminem & Dre", "X") == k("Eminem", "X (feat. Dre)")
    assert k("Dua Lipa", "Levitating") != k("Dua Lipa feat. DaBaby", "Levitating")
    assert k("A", "Song Part. 2") != k("A", "Song Part. 3") and k("A", "Part 2") != k("A", "Part 3")


def test_clean_keeps_dots():
    for s in ("T.N.T.", "...Baby", "- - - / Dawning", "Damage, Inc."):
        assert analyze.clean(s) == s
    assert analyze.clean(" - X - ") == "X"
    assert analyze.clean_title("A (feat – B)", "Z") == "A (feat – B)"


def test_write_keeps_multi_values_and_full_date(tmp_path):
    p = make_flac(tmp_path / "a.flac", 1, {"title": "A", "genre": ["Hip Hop", "Pop Rap"], "date": "2014-06-20",
                                          "isrc": ["I1", "I2"]})
    organize.write_tags(p, {"title": "B", "genre": "Hip Hop", "date": "2014", "isrc": "I1"})
    f = FLAC(str(p))
    assert (f["title"], f["genre"], f["date"], f["isrc"]) == (["B"], ["Hip Hop", "Pop Rap"], ["2014-06-20"], ["I1", "I2"])
    organize.write_tags(p, {"genre": "Rock", "date": "2015"})  # valor diferente continua sendo gravado
    f = FLAC(str(p))
    assert f["genre"] == ["Rock"] and f["date"] == ["2015"]


def _runner(tmp_path):
    path = tmp_path / "l.db"
    c = db.connect(path)
    db.migrate(c)
    return c, JobRunner(path)


def test_move_and_undo_restore_everything(tmp_path, monkeypatch):
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
    monkeypatch.setattr(covers, "fetch", lambda url: png)
    c, r = _runner(tmp_path)
    p = make_flac(tmp_path / "s" / "01 X.flac", 1, {**_t("X"), "genre": ["A", "B"], "label": ["L1", "L2"]})
    before = dict(FLAC(str(p)).tags.as_dict())
    scan_file(c, p, None)
    _job(c)
    c.execute("UPDATE proposals SET title='Y', genre='C', label='L3', barcode='9', cover='http://x'")
    c.commit()
    j = r.start_organize(1, str(tmp_path / "s"), "artist_album", "move", True, True)
    r.wait(j, 20)
    moved = next((tmp_path / "s").rglob("*.flac"))
    assert FLAC(str(moved))["genre"] == ["C"] and FLAC(str(moved)).pictures
    u = r.start_undo(j)
    r.wait(u, 20)
    assert dict(FLAC(str(p)).tags.as_dict()) == before and not FLAC(str(p)).pictures


def test_access_denied_retries_and_failed_can_be_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(organize.time, "sleep", lambda s: None)
    c, r = _runner(tmp_path)
    scan_file(c, make_flac(tmp_path / "s" / "01 X.flac", 1, _t("X")), None)
    _job(c)
    real, n = os.replace, [0]

    def flaky(a, b, fail=2):
        n[0] += 1
        if n[0] <= fail:
            raise PermissionError(13, "Acesso negado")
        return real(a, b)
    monkeypatch.setattr(organize.os, "replace", flaky)
    out = tmp_path / "out"
    j = r.start_organize(1, str(out), "artist_album", "copy", True, True)
    r.wait(j, 20)
    assert r.get(j)["errors"] == 0 and len(list(out.rglob("*.flac"))) == 1
    n[0] = -999999  # nada mais falha
    # repetir a organização não copia de novo
    assert organize.build_plan(c, 1, str(out), "artist_album")[0]["note"] == "Já copiada antes"
    # falha definitiva: sem .mlo-tmp, marcada como erro, e dá para tentar de novo
    monkeypatch.setattr(organize.os, "replace", lambda a, b: (_ for _ in ()).throw(PermissionError(13, "não")))
    out2 = tmp_path / "out2"
    j = r.start_organize(1, str(out2), "artist_album", "copy", True, True)
    r.wait(j, 20)
    assert r.get(j)["errors"] == 1 and "não foram organizados" in r.get(j)["message"]
    assert not list(out2.rglob("*.mlo-tmp"))
    monkeypatch.setattr(organize.os, "replace", real)
    r.retry_failed(j)
    r.wait(j, 20)
    assert r.get(j)["errors"] == 0 and len(list(out2.rglob("*.flac"))) == 1


def test_lyrics_waits_on_429(monkeypatch):
    class R:
        def __init__(self, code):
            self.status_code, self.headers = code, {"retry-after": "0"}

        def raise_for_status(self):
            assert self.status_code == 200

        def json(self):
            return {"plainLyrics": "la la"}
    seq = [R(429), R(429), R(200)]
    monkeypatch.setattr(online, "LRCLIB_RATE", online.Rate(1000))
    monkeypatch.setattr(online, "client", lambda: type("C", (), {"get": lambda self, *a, **k: seq.pop(0)})())
    assert online.find_lyrics({"artist": "A", "title": "B"}, 10) == "la la"


def test_dead_cover_link_tries_other_source(tmp_path, monkeypatch):
    def fetch(url):
        if url == "morto":
            raise ValueError("404")
        return b"\xff\xd8capa"
    monkeypatch.setattr(covers, "fetch", fetch)
    monkeypatch.setattr(covers, "other_cover", lambda a, b, c: "vivo")
    p = make_flac(tmp_path / "a.flac", 1, {"title": "A"})
    assert organize.write_tags(p, {"title": "A", "cover": "morto"}) is None
    assert FLAC(str(p)).pictures


def test_reanalysis_keeps_online_result(conn, tmp_path):
    scan_file(conn, make_flac(tmp_path / "d" / "01 X.flac", 1, _t("X")), None)
    _job(conn)
    online.apply_details(conn, 1, {"date": "2020"}, only_missing=True, source="deezer")
    analyze.analyze_job(conn, 1)
    r = conn.execute("SELECT date, source, confidence FROM proposals").fetchone()
    assert r["source"] == "deezer" and r["date"] == "2020" and r["confidence"] >= 90


def test_wavpack_custom_rate(tmp_path):
    meta = bytes([0x27 | 0x40, 2]) + (176400).to_bytes(3, "little") + b"\0"
    flags = 1 | 15 << 23
    head = b"wvpk" + (24 + len(meta)).to_bytes(4, "little") + b"\x10\x04\0\0" + (1764000).to_bytes(4, "little") \
        + bytes(8) + flags.to_bytes(4, "little") + bytes(4)
    p = tmp_path / "x.wv"
    p.write_bytes(head + meta + bytes(64))
    r = read_tags(p)
    assert r.error is None and r.duration == 10 and r.info["samplerate"] == 176400
