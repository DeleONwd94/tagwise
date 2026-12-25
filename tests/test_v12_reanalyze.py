"""Reanalisar não troca o que foi achado online por um chute do nome do arquivo/pasta."""
from mlo import analyze, auto, online
from mlo.scanner import scan_file
from tests.test_v11 import _job, make_flac


def test_reanalysis_keeps_online_title_over_filename_guess(conn, tmp_path):
    # arquivos sem tags (comparativo às cegas): título vem do nome, álbum da pasta
    for n in ("faixa_010", "faixa_011"):
        scan_file(conn, make_flac(tmp_path / "soltas" / f"{n}.flac", 1), None)
    _job(conn)
    fid = conn.execute("SELECT id FROM files WHERE path LIKE '%faixa_010%'").fetchone()["id"]
    online.apply_details(conn, fid, {"title": "Redimir", "artist": "Pitty", "album": "MATRIZ",
                                     "albumartist": "Pitty"}, source="acoustid")
    conn.execute("UPDATE proposals SET confidence=90 WHERE file_id=?", (fid,))
    conn.commit()
    analyze.analyze_job(conn, 1)
    r = dict(conn.execute("SELECT * FROM proposals WHERE file_id=?", (fid,)).fetchone())
    assert (r["title"], r["artist"], r["album"]) == ("Redimir", "Pitty", "MATRIZ")
    assert r["source"] == "acoustid"


def test_reanalysis_tag_title_still_wins(conn, tmp_path):
    # com título na tag, a tag continua valendo (só os chutes cedem ao achado online)
    scan_file(conn, make_flac(tmp_path / "d" / "01 X.flac", 1, {"title": "X", "artist": "Ed", "album": "A"}), None)
    _job(conn)
    online.apply_details(conn, 1, {"title": "Outra"}, source="deezer")
    analyze.analyze_job(conn, 1)
    assert conn.execute("SELECT title FROM proposals").fetchone()["title"] == "X"


def test_auto_safe_never_from_filename_guess(conn, tmp_path):
    test_reanalysis_keeps_online_title_over_filename_guess(conn, tmp_path)
    for r in conn.execute("SELECT * FROM proposals").fetchall():
        r = dict(r)
        if auto.is_safe(r):
            assert not r["title"].startswith("faixa")
