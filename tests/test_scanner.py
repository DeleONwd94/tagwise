import hashlib
import time

from mlo.scanner import iter_audio_files, scan_file
from tests.conftest import make_wav


def _job(conn):
    return conn.execute("INSERT INTO jobs(kind,status,roots,created_at,updated_at) "
                        "VALUES('scan','running','[]','x','x')").lastrowid


def test_iter_filters_ext(tmp_path):
    make_wav(tmp_path / "a.wav"); make_wav(tmp_path / "sub" / "b.WAV"); make_wav(tmp_path / "c.wav")
    (tmp_path / "n.txt").write_text("x"); (tmp_path / "capa.JPG").write_bytes(b"x")
    assert len(list(iter_audio_files([tmp_path]))) == 3


def test_scan_file_persists(conn, tmp_path):
    p = make_wav(tmp_path / "Zé" / "01 - Ó.wav", tags={"artist": "Zé Vaqueiro"})
    assert scan_file(conn, p, _job(conn)) == "scanned"
    row = conn.execute("SELECT t.artist FROM files f JOIN tags_original t ON t.file_id=f.id").fetchone()
    assert row["artist"] == "Zé Vaqueiro"


def test_rescan_unchanged_skipped(conn, tmp_path):
    p = make_wav(tmp_path / "a.wav"); j = _job(conn)
    scan_file(conn, p, j)
    assert scan_file(conn, p, j) == "skipped"


def test_rescan_changed(conn, tmp_path):
    p = make_wav(tmp_path / "a.wav", tags={"artist": "A"}); j = _job(conn)
    scan_file(conn, p, j)
    time.sleep(0.05)
    make_wav(p, seconds=2, tags={"artist": "B"})
    assert scan_file(conn, p, j) == "scanned"
    assert conn.execute("SELECT artist FROM tags_original").fetchone()[0] == "B"
    assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 1


def test_source_untouched(conn, tmp_path):
    p = make_wav(tmp_path / "a.wav", tags={"artist": "A"})
    before = (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
    scan_file(conn, p, _job(conn))
    assert (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns) == before


def test_corrupt_recorded(conn, tmp_path):
    p = tmp_path / "x.mp3"; p.write_bytes(b"lixo" * 10)
    assert scan_file(conn, p, _job(conn)) == "error"
    assert conn.execute("SELECT error FROM files").fetchone()[0]


def test_error_row_rescanned(conn, tmp_path):
    p = tmp_path / "x.mp3"; p.write_bytes(b"lixo" * 10); j = _job(conn)
    scan_file(conn, p, j)
    assert scan_file(conn, p, j) == "error"


def test_skip_updates_job_id(conn, tmp_path):
    p = make_wav(tmp_path / "a.wav")
    scan_file(conn, p, _job(conn)); j2 = _job(conn)
    assert scan_file(conn, p, j2) == "skipped"
    assert conn.execute("SELECT job_id FROM files").fetchone()[0] == j2
