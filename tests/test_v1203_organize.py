"""1.2.0.3: letra/capa só vão com a música; mesmo nome em outro formato vai para revisão; pasta de
arquivo que sumiu é limpa no fim."""
import pytest

from mlo import analyze, db, organize
from mlo.jobs import JobRunner
from mlo.scanner import scan_file
from tests.conftest import make_wav

TAGS = {"artist": "Ana", "album": "Disco", "title": "Song", "tracknumber": "1"}


@pytest.fixture
def runner(tmp_path):
    p = tmp_path / "j.db"
    c = db.connect(p); db.migrate(c); c.close()
    return JobRunner(p)


def _scan(runner, folder):
    j = runner.start_scan([folder]); runner.wait(j, 20)
    return j


def _vanish(monkeypatch, name):
    """O arquivo some (o Aurral trocou por outro) logo antes de ser movido."""
    real = organize.execute_op

    def op(conn, o, row=None, cleanup=True):
        if o["src"].endswith(name):
            from pathlib import Path
            Path(o["src"]).unlink(missing_ok=True)
        return real(conn, o, row=row, cleanup=cleanup)

    monkeypatch.setattr(organize, "execute_op", op)


def _organize(runner, scan, dest):
    org = runner.start_organize(scan, str(dest), "artist_album", "move", False, True, images=True, lyrics=True)
    runner.wait(org, 30)
    return org


def _ops(runner, org):
    c = db.connect(runner.db_path)
    try:
        return [dict(r) for r in c.execute("SELECT * FROM operations WHERE job_id=? ORDER BY id", (org,))]
    finally:
        c.close()


def test_plan_skips_same_name_other_format(tmp_path):
    conn = db.connect(tmp_path / "p.db"); db.migrate(conn)
    src = tmp_path / "in"
    make_wav(src / "01 - Song.wav", 1, TAGS)
    out = tmp_path / "out" / "Ana" / "Disco"
    out.mkdir(parents=True)
    (out / "01 - Song.mp3").write_bytes(b"old mp3")
    scan_file(conn, src / "01 - Song.wav", None)
    conn.execute("INSERT INTO jobs(id,kind,status,roots,created_at,updated_at) VALUES(1,'scan','completed','[]','','')")
    conn.execute("UPDATE files SET job_id=1"); conn.commit()
    analyze.analyze_job(conn, 1)
    plan = organize.build_plan(conn, 1, str(tmp_path / "out"), "artist_album")
    item = [p for p in plan if p.get("file_id")][0]
    assert item["status"] == "skip" and item.get("review") is True
    assert item["note"] == "Já existe no destino em .mp3"


def test_lyric_stays_when_song_vanishes(runner, tmp_path, monkeypatch):
    src = tmp_path / "in" / "A"
    make_wav(src / "01 - Song.wav", 1, TAGS)
    (src / "01 - Song.lrc").write_text("[00:01]la", encoding="utf-8")
    scan = _scan(runner, tmp_path / "in")
    _vanish(monkeypatch, "01 - Song.wav")
    org = _organize(runner, scan, tmp_path / "out")
    assert (src / "01 - Song.lrc").exists()
    assert not list((tmp_path / "out").rglob("*.lrc")) if (tmp_path / "out").exists() else True
    lyr = [o for o in _ops(runner, org) if o["src"].endswith(".lrc")][0]
    assert lyr["status"] == "error" and lyr["error"] == "A música não foi organizada"


def test_lrclib_lyric_not_written_when_song_fails(runner, tmp_path, monkeypatch):
    src = tmp_path / "in" / "A"
    make_wav(src / "01 - Song.wav", 1, TAGS)
    scan = _scan(runner, tmp_path / "in")
    c = db.connect(runner.db_path)
    with c:
        c.execute("UPDATE proposals SET lyrics='[00:01]la'")
    c.close()
    _vanish(monkeypatch, "01 - Song.wav")
    org = _organize(runner, scan, tmp_path / "out")
    assert not list((tmp_path / "out").rglob("*.lrc")) if (tmp_path / "out").exists() else True
    lyr = [o for o in _ops(runner, org) if o["src"].startswith(organize.LRCLIB)][0]
    assert lyr["status"] == "error" and lyr["error"] == "A música não foi organizada"


def test_folder_image_stays_when_no_song_moved(runner, tmp_path, monkeypatch):
    src = tmp_path / "in" / "A"
    make_wav(src / "01 - Song.wav", 1, TAGS)
    (src / "cover.jpg").write_bytes(b"\xff\xd8img")
    scan = _scan(runner, tmp_path / "in")
    _vanish(monkeypatch, "01 - Song.wav")
    org = _organize(runner, scan, tmp_path / "out")
    assert (src / "cover.jpg").exists()
    img = [o for o in _ops(runner, org) if o["src"].endswith("cover.jpg")][0]
    assert img["status"] == "error" and img["error"] == "A música não foi organizada"


def test_image_follows_when_one_song_moved(runner, tmp_path, monkeypatch):
    src = tmp_path / "in" / "A"
    make_wav(src / "01 - Song.wav", 1, TAGS)
    make_wav(src / "02 - Other.wav", 2, {**TAGS, "title": "Other", "tracknumber": "2"})
    (src / "cover.jpg").write_bytes(b"\xff\xd8img")
    scan = _scan(runner, tmp_path / "in")
    _vanish(monkeypatch, "01 - Song.wav")
    _organize(runner, scan, tmp_path / "out")
    assert (tmp_path / "out" / "Ana" / "Disco" / "cover.jpg").exists()


def test_empty_dir_removed_when_source_vanished(runner, tmp_path, monkeypatch):
    sub = tmp_path / "in" / "Artista" / "Album"
    make_wav(sub / "01 - Song.wav", 1, TAGS)
    scan = _scan(runner, tmp_path / "in")
    _vanish(monkeypatch, "01 - Song.wav")
    _organize(runner, scan, tmp_path / "out")
    assert not (tmp_path / "in" / "Artista").exists()
    assert (tmp_path / "in").exists()


def test_shared_lrc_follows_moved_one(runner, tmp_path, monkeypatch):
    src = tmp_path / "in" / "A"
    make_wav(src / "01 - Song.wav", 1, TAGS)
    (src / "01 - Song.lrc").write_text("[00:01]la", encoding="utf-8")
    scan = _scan(runner, tmp_path / "in")
    org = _organize(runner, scan, tmp_path / "out")
    moved = tmp_path / "out" / "Ana" / "Disco"
    assert (moved / "01 - Song.lrc").exists() and not (src / "01 - Song.lrc").exists()
    assert all(o["status"] == "done" for o in _ops(runner, org))


# ---------- revisão final ----------
def test_lrclib_lyric_for_song_already_in_place(runner, tmp_path):
    lib = tmp_path / "lib"
    make_wav(lib / "Ana" / "Disco" / "01 - Song.wav", 1, TAGS)
    make_wav(tmp_path / "in" / "02 - Other.wav", 2, {**TAGS, "title": "Other", "tracknumber": "2"})
    scan = runner.start_scan([lib, tmp_path / "in"]); runner.wait(scan, 20)
    c = db.connect(runner.db_path)
    with c:
        c.execute("UPDATE proposals SET lyrics='[00:01]la'")
    c.close()
    org = runner.start_organize(scan, str(lib), "artist_album", "copy", False, True, lyrics=True)
    runner.wait(org, 30)
    assert (lib / "Ana" / "Disco" / "01 - Song.lrc").exists()
    assert all(o["status"] == "done" for o in _ops(runner, org)), _ops(runner, org)


def test_move_to_review_takes_folder_cover_when_folder_empties(runner, tmp_path):
    src = tmp_path / "in" / "A"
    make_wav(src / "01 - Song.wav", 1, TAGS)
    (src / "cover.jpg").write_bytes(b"\xff\xd8img")
    scan = _scan(runner, tmp_path / "in")
    c = db.connect(runner.db_path)
    ids = {r[0] for r in c.execute("SELECT id FROM files WHERE job_id=?", (scan,))}
    c.close()
    job = runner.start_move_to(scan, ids, str(tmp_path / "in" / "_Revisar"))
    runner.wait(job, 20)
    assert (tmp_path / "in" / "_Revisar" / "A" / "cover.jpg").exists()
    assert not src.exists()


def test_move_to_review_leaves_cover_when_other_song_stays(runner, tmp_path):
    src = tmp_path / "in" / "A"
    make_wav(src / "01 - Song.wav", 1, TAGS)
    make_wav(src / "02 - Other.wav", 2, {**TAGS, "title": "Other", "tracknumber": "2"})
    (src / "cover.jpg").write_bytes(b"\xff\xd8img")
    scan = _scan(runner, tmp_path / "in")
    c = db.connect(runner.db_path)
    one = {c.execute("SELECT id FROM files WHERE job_id=? AND path LIKE '%01 - Song%'", (scan,)).fetchone()[0]}
    c.close()
    job = runner.start_move_to(scan, one, str(tmp_path / "in" / "_Revisar"))
    runner.wait(job, 20)
    assert (src / "cover.jpg").exists()


def test_lyric_ops_before_songs_do_not_hang(runner, tmp_path):
    """Letras do LRCLIB inseridas ANTES das músicas: as 4 vagas não podem ficar todas esperando."""
    import json
    src = tmp_path / "in"
    make_wav(src / "01 - Song.wav", 1, TAGS)
    scan = _scan(runner, src)
    c = db.connect(runner.db_path)
    fid = c.execute("SELECT id FROM files WHERE job_id=?", (scan,)).fetchone()[0]
    with c:
        c.execute("UPDATE proposals SET lyrics='[00:01]la'")
        job = c.execute("INSERT INTO jobs(kind,status,roots,params,created_at,updated_at) VALUES('organize','queued',?,?,'x','x')",
                        (json.dumps([str(tmp_path / "out")]), json.dumps({"scan_job": scan, "mode": "move", "write_tags": False}))).lastrowid
        out = tmp_path / "out" / "01 - Song.wav"
        for i in range(6):
            c.execute("INSERT INTO operations(job_id,file_id,src,dst,mode,write_tags) VALUES(?,?,?,?,'move',0)",
                      (job, fid, f"{organize.LRCLIB}{fid}", str(out.with_name(f"x{i}.lrc"))))
        c.execute("INSERT INTO operations(job_id,file_id,src,dst,mode,write_tags) VALUES(?,?,?,?,'move',0)",
                  (job, fid, str(src / "01 - Song.wav"), str(out)))
    c.close()
    runner._launch(job)
    done = runner.wait(job, 20)
    assert done["status"] == "completed", done
    assert out.exists()
