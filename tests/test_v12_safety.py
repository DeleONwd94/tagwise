"""v1.2: organizar não leva música com dúvida nem não identificada; pasta genérica não vira álbum."""
from mlo import organize
from tests.conftest import make_wav
from tests.test_analyze_organize import _scan


def _three(conn, tmp_path):
    files = [make_wav(tmp_path / "src" / f"{n}.wav", tags={"artist": "Zé", "title": n, "album": "Disco"})
             for n in ("a", "b", "c")]
    job = _scan(conn, files)
    ids = [r[0] for r in conn.execute("SELECT id FROM files WHERE job_id=? ORDER BY path", (job,))]
    return job, ids


def _set(conn, fid, **kw):
    sets = ", ".join(f"{k}=?" for k in kw)
    conn.execute(f"UPDATE proposals SET {sets} WHERE file_id=?", (*kw.values(), fid))
    conn.commit()


def _item(plan, fid):
    return next(p for p in plan if p["file_id"] == fid)


def test_plan_skips_unsure(conn, tmp_path):
    job, ids = _three(conn, tmp_path)
    _set(conn, ids[0], online_status="unsure", confidence=60, source="deezer")
    plan = organize.build_plan(conn, job, str(tmp_path / "out"), "artist_album")
    assert (_item(plan, ids[0])["status"], _item(plan, ids[0])["note"]) == ("skip", "Precisa de revisão")
    plan = organize.build_plan(conn, job, str(tmp_path / "out"), "artist_album", include_unsure=True)
    assert _item(plan, ids[0])["status"] == "ok"


def test_plan_skips_low_confidence(conn, tmp_path):
    job, ids = _three(conn, tmp_path)
    _set(conn, ids[0], confidence=65, source="deezer")
    plan = organize.build_plan(conn, job, str(tmp_path / "out"), "artist_album")
    assert _item(plan, ids[0])["status"] == "skip"


def test_plan_skips_unidentified(conn, tmp_path):
    job, ids = _three(conn, tmp_path)
    _set(conn, ids[0], source="local", artist=None)
    for inc in (False, True):
        plan = organize.build_plan(conn, job, str(tmp_path / "out"), "artist_album", include_unsure=inc)
        assert (_item(plan, ids[0])["status"], _item(plan, ids[0])["note"]) == ("skip", "Não identificada")


def test_edited_is_never_skipped(conn, tmp_path):
    job, ids = _three(conn, tmp_path)
    _set(conn, ids[0], edited=1, confidence=40, online_status="unsure")
    plan = organize.build_plan(conn, job, str(tmp_path / "out"), "artist_album")
    assert _item(plan, ids[0])["status"] == "ok"


def test_plan_file_ids_filter(conn, tmp_path):
    job, ids = _three(conn, tmp_path)
    plan = organize.build_plan(conn, job, str(tmp_path / "out"), "artist_album", file_ids={ids[1]})
    assert [p["file_id"] for p in plan] == [ids[1]]


def test_generic_folder_not_album(conn, tmp_path):
    job = _scan(conn, [make_wav(tmp_path / "tmp" / "_MOVER" / f"faixa_00{i}.wav") for i in (1, 2)])
    albums = [r[0] for r in conn.execute("SELECT album FROM proposals")]
    assert albums == [None, None]
