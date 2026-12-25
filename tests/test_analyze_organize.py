import json

from mlo import analyze, organize
from mlo.jobs import JobRunner
from mlo.scanner import iter_audio_files, scan_file
from tests.conftest import make_wav


def test_parse_filename():
    assert analyze.parse_filename("01 Ed Sheeran - Sing.flac") == {"track": "1", "artist": "Ed Sheeran", "title": "Sing"}
    assert analyze.parse_filename("03 - Faculdade da Pinga.mp3.mp3")["title"] == "Faculdade da Pinga"
    assert analyze.parse_filename("Musica.mp3") == {"track": None, "artist": None, "title": "Musica"}


def test_parse_folder_and_key():
    assert analyze.parse_folder("2014 - Multiply") == {"album": "Multiply", "year": "2014"}
    assert analyze.parse_folder("Multiply (2014)") == {"album": "Multiply", "year": "2014"}
    assert analyze.key("PPA 10 Anos EP2 Ao Vivo") == analyze.key("PPA 10 Anos, EP2 (Ao Vivo)")


def test_ignores_macos_junk(tmp_path):
    make_wav(tmp_path / "a.wav"); make_wav(tmp_path / "._a.wav")
    assert [p.name for p in iter_audio_files([tmp_path])] == ["a.wav"]


def _scan(conn, files):
    job = conn.execute("INSERT INTO jobs(kind,status,roots,created_at,updated_at) "
                       "VALUES('scan','running','[]','x','x')").lastrowid
    for p in files:
        scan_file(conn, p, job)
    analyze.analyze_job(conn, job)
    return job


def test_folder_coherence_and_unknown_album(conn, tmp_path):
    d = tmp_path / "PPA 10 Anos EP1 Ao Vivo"
    files = [make_wav(d / f"0{i} PPA - Faixa {i}.wav", tags={"artist": "PPA", "title": f"Faixa {i}",
                                                           "album": "PPA 10 Anos, EP1 (Ao Vivo)"}) for i in range(1, 4)]
    files.append(make_wav(d / "04 PPA - Sucesso.wav", tags={"artist": "PPA", "title": "Sucesso",
                                                           "album": "Sucesso nas repúblicas"}))
    files.append(make_wav(d / "05 PPA - Outra.wav", tags={"artist": "PPA", "title": "Outra", "album": "Unknown Album"}))
    _scan(conn, files)
    rows = conn.execute("SELECT album, tracknumber, issues FROM proposals ORDER BY file_id").fetchall()
    assert all(r["album"] == "PPA 10 Anos, EP1 (Ao Vivo)" for r in rows)
    assert rows[4]["tracknumber"] == "5"
    assert any("diferente" in i for i in json.loads(rows[3]["issues"]))


def test_duplicates_keep_best(conn, tmp_path):
    a = make_wav(tmp_path / "x" / "Song.wav", tags={"artist": "Zé", "title": "Song"})
    b = make_wav(tmp_path / "y" / "Song (copia).wav", tags={"artist": "Zé", "title": "Song"})
    _scan(conn, [a, b])
    dups = conn.execute("SELECT COUNT(*) FROM proposals WHERE dup_of IS NOT NULL").fetchone()[0]
    assert dups == 1


def test_same_song_on_other_album_is_not_duplicate(conn, tmp_path):
    """A faixa do álbum original e a mesma faixa numa coletânea/trilha: as duas ficam (álbum completo)."""
    a = make_wav(tmp_path / "x" / "01 - Song.wav", tags={"artist": "Zé", "title": "Song", "album": "Disco"})
    b = make_wav(tmp_path / "y" / "05 - Song.wav", tags={"artist": "Zé", "title": "Song", "album": "Trilha"})
    c = make_wav(tmp_path / "z" / "01 - Song.wav", tags={"artist": "Zé", "title": "Song", "album": "Disco"})
    _scan(conn, [a, b, c])
    dups = conn.execute("SELECT COUNT(*) FROM proposals WHERE dup_of IS NOT NULL").fetchone()[0]
    assert dups == 1  # só a segunda cópia do mesmo álbum


def test_dest_for_safe_names():
    p = {"albumartist": "AC/DC", "artist": "AC/DC", "album": "Back: In Black", "title": "Hells Bells?",
         "tracknumber": "1", "date": "1980"}
    assert organize.dest_for(p, "artist_album") == "AC-DC/Back - In Black/01 - Hells Bells"
    assert organize.dest_for({**p, "album": None, "tracknumber": None}, "artist_album") == "AC-DC/Singles/Hells Bells"


def test_organize_copy_and_undo(tmp_path):
    from mlo import db
    dbp = tmp_path / "t.db"
    c = db.connect(dbp); db.migrate(c); c.close()
    src = tmp_path / "src"
    make_wav(src / "Artista X - Musica Y.wav")
    r = JobRunner(dbp)
    scan = r.start_scan([src]); r.wait(scan, 10)
    dest = tmp_path / "dest"
    org = r.start_organize(scan, str(dest), "artist_album", "copy", True, True); r.wait(org, 10)
    out = list(dest.rglob("*.wav"))
    assert [p.relative_to(dest).as_posix() for p in out] == ["Artista X/Singles/Musica Y.wav"]
    assert (src / "Artista X - Musica Y.wav").exists()
    und = r.start_undo(org); r.wait(und, 10)
    assert not list(dest.rglob("*.wav"))


def test_dest_for_non_numeric_track_has_no_dash():
    p = {"title": "Title", "artist": "Artist", "albumartist": "Artist", "album": "Album", "tracknumber": "A1"}
    assert organize.dest_for(p, "artist_album") == "Artist/Album/Title"
    assert organize.dest_for(dict(p, tracknumber="1"), "artist_album") == "Artist/Album/01 - Title"


def test_gone_file_is_not_a_duplicate_keeper(conn, tmp_path):
    """A melhor versão foi descartada: a cópia que sobrou não vira 'Duplicata' dela."""
    a = make_wav(tmp_path / "x" / "Song.wav", tags={"artist": "Zé", "title": "Song"})
    b = make_wav(tmp_path / "y" / "Song (copia).wav", tags={"artist": "Zé", "title": "Song"})
    job = _scan(conn, [a, b])
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE dup_of IS NOT NULL").fetchone()[0] == 1
    with conn:
        conn.execute("UPDATE files SET gone='discard' WHERE id=(SELECT file_id FROM proposals WHERE dup_of IS NULL)")
    analyze.analyze_job(conn, job)
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE dup_of IS NOT NULL").fetchone()[0] == 0
