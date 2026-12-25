"""v1.1.5: WavPack com taxa de amostragem fora da tabela (flag 15) não pode quebrar as tags."""
import struct
from pathlib import Path

import mutagen

import mlo  # noqa: F401  (aplica a correção do mutagen)


def _wavpack_custom_rate(path, rate=176400):
    """WavPack mínimo, gerado aqui, com taxa fora da tabela (flag 15) e a taxa real no cabeçalho WAV do 1º bloco."""
    fmt = struct.pack("<HHIIHH", 1, 2, rate, rate * 4, 4, 16)
    riff = b"RIFF" + bytes(4) + b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + bytes(4)
    body = bytes([0x21, len(riff) // 2]) + riff + bytes(4096)
    head = b"wvpk" + struct.pack("<IHBBIIIII", 24 + len(body), 0x410, 0, 0, rate * 10, 0, rate * 10, 1 | 15 << 23, 0)
    path.write_bytes(head + body)


def test_wavpack_custom_rate_reads_and_writes(tmp_path):
    f = tmp_path / "x.wv"
    _wavpack_custom_rate(f)
    a = mutagen.File(str(f), easy=True)
    assert a.info.sample_rate == 176400
    a["title"] = "Bad"
    a.save()
    assert str(mutagen.File(str(f), easy=True)["title"]) == "Bad"


# --- duplicadas -----------------------------------------------------------------------------------
import numpy as np  # noqa: E402

from mlo import analyze, db  # noqa: E402
from mlo.jobs import JobRunner  # noqa: E402
from tests.conftest import make_wav  # noqa: E402
from tests.test_analyze_organize import _scan  # noqa: E402


def _fp(seed):
    return np.random.default_rng(seed).integers(0, 2**32, 300, dtype=np.uint32).tobytes()


def test_same_recording():
    assert analyze.same_recording(_fp(1), _fp(1))
    assert not analyze.same_recording(_fp(1), _fp(2))


def test_same_sound_same_album_is_duplicate_even_with_other_title(conn, tmp_path):
    """A pesquisa online trouxe outra grafia do título: o som igual mostra que é a mesma música."""
    a = make_wav(tmp_path / "Curtain Call_ The Hits" / "01 Eminem - Fack.wav",
                 tags={"artist": "Eminem", "title": "Fack", "album": "Curtain Call: The Hits"})
    b = make_wav(tmp_path / "Curtain Call - The Hits" / "01 - Fack (explicit).wav",
                 tags={"artist": "Eminem", "title": "Fack (explicit)", "album": "Curtain Call - The Hits"})
    job = _scan(conn, [a, b])
    conn.execute("UPDATE files SET sound=?", (_fp(7),))
    analyze.analyze_job(conn, job); conn.commit()
    r = conn.execute("SELECT f.path FROM proposals p JOIN files f ON f.id=p.file_id WHERE p.dup_of IS NOT NULL").fetchall()
    assert [Path(x["path"]).name for x in r] == ["01 Eminem - Fack.wav"]  # fica a de nome organizado


def test_other_sound_same_album_is_not_duplicate(conn, tmp_path):
    a = make_wav(tmp_path / "A" / "01 - Um.wav", tags={"artist": "X", "title": "Um", "album": "A"})
    b = make_wav(tmp_path / "A" / "02 - Dois.wav", tags={"artist": "X", "title": "Dois", "album": "A"})
    job = _scan(conn, [a, b])
    conn.execute("UPDATE files SET sound=? WHERE path=?", (_fp(1), str(a)))
    conn.execute("UPDATE files SET sound=? WHERE path=?", (_fp(2), str(b)))
    analyze.analyze_job(conn, job); conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE dup_of IS NOT NULL").fetchone()[0] == 0


def _runner(tmp_path):
    dbp = tmp_path / "t.db"
    c = db.connect(dbp); db.migrate(c); c.close()
    return JobRunner(dbp)


def test_dedupe_moves_copies_aside_and_undo(tmp_path):
    lib = tmp_path / "Storage"
    make_wav(lib / "Eminem" / "8 Mile" / "01 - 8 Mile.wav", tags={"artist": "Eminem", "title": "8 Mile", "album": "8 Mile"})
    make_wav(lib / "Eminem" / "8 Mile" / "01 8 Mile.wav", tags={"artist": "Eminem", "title": "8 Mile", "album": "8 Mile"})
    (lib / "Eminem" / "8 Mile" / "01 8 Mile.lrc").write_text("[00:01]oi", encoding="utf-8")
    r = _runner(tmp_path)
    scan = r.start_scan([lib]); r.wait(scan, 10)
    job = r.start_dedupe(scan); r.wait(job, 10)
    aside = lib / "_Duplicadas" / "Eminem" / "8 Mile"
    assert sorted(p.name for p in aside.iterdir()) == ["01 8 Mile.lrc", "01 8 Mile.wav"]
    assert (lib / "Eminem" / "8 Mile" / "01 - 8 Mile.wav").exists()
    scan2 = r.start_scan([lib]); r.wait(scan2, 10)  # a pasta _Duplicadas não entra em nova análise
    assert r.get(scan2)["total"] == 1
    und = r.start_undo(job); r.wait(und, 10)
    assert (lib / "Eminem" / "8 Mile" / "01 8 Mile.wav").exists()


def test_organize_skips_song_already_in_destination(tmp_path):
    src, dest = tmp_path / "ALL", tmp_path / "Storage"
    make_wav(src / "Eminem" / "8 Mile" / "01 - 8 Mile.wav", tags={"artist": "Eminem", "title": "8 Mile",
                                                                  "album": "8 Mile", "tracknumber": "1"})
    make_wav(dest / "Eminem" / "8 Mile" / "01 8 Mile (antigo).wav", tags={"artist": "Eminem", "title": "8 Mile"})
    r = _runner(tmp_path)
    scan = r.start_scan([src]); r.wait(scan, 10)
    org = r.start_organize(scan, str(dest), "artist_album", "move", True, True); r.wait(org, 10)
    assert sorted(p.name for p in (dest / "Eminem" / "8 Mile").iterdir()) == ["01 8 Mile (antigo).wav"]
    assert (src / "Eminem" / "8 Mile" / "01 - 8 Mile.wav").exists()  # não foi levada (já estava lá)


def test_inplace_on_artist_folder_does_not_nest_artist(tmp_path):
    """Reorganizar no lugar 'Storage/Eminem' criava 'Storage/Eminem/Eminem/...'."""
    from fastapi.testclient import TestClient
    from mlo.web import create_app
    from tests.test_settings_extras import _scan as web_scan
    art = tmp_path / "Storage" / "Eminem"
    make_wav(art / "Curtain Call_ The Hits" / "02 Eminem - FACK.wav",
             tags={"artist": "Eminem", "album": "Curtain Call", "title": "FACK", "tracknumber": "2"})
    make_wav(art / "8 Mile" / "01 - 8 Mile.wav", tags={"artist": "Eminem", "album": "8 Mile", "title": "8 Mile",
                                                       "tracknumber": "1"})
    with TestClient(create_app(tmp_path / "data")) as c:
        jid = web_scan(c, art)
        r = c.post("/organize", data={"job": jid, "dest": "", "pattern": "artist_album", "mode": "inplace",
                                      "write_tags": "1", "skip_dups": "1"}, follow_redirects=False)
        c.app.state.runner.wait(int(r.headers["location"].rsplit("/", 1)[1]), 10)
    assert (art / "Curtain Call" / "02 - FACK.wav").exists()
    assert (art / "8 Mile" / "01 - 8 Mile.wav").exists()
    assert not (art / "Eminem").exists()


def test_remix_with_same_start_is_not_duplicate(conn, tmp_path):
    """'Sapphire' x 'Sapphire (remix)': começam iguais, mas são versões diferentes."""
    a = make_wav(tmp_path / "Play" / "02 - Sapphire.wav", tags={"artist": "Ed", "title": "Sapphire", "album": "Play"})
    b = make_wav(tmp_path / "Play" / "25 - Sapphire (remix).wav",
                 tags={"artist": "Ed", "title": "Sapphire (remix)", "album": "Play"})
    job = _scan(conn, [a, b])
    conn.execute("UPDATE files SET sound=?", (_fp(3),))
    analyze.analyze_job(conn, job); conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE dup_of IS NOT NULL").fetchone()[0] == 0
