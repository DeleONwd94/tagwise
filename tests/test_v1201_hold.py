"""v1.2.0.1: marcas presas ao arquivo (Para revisar / Não organizar) que valem em novas análises,
no Organizar e no modo automático."""
import pytest
from fastapi.testclient import TestClient

from mlo import auto, db, organize
from mlo.scanner import scan_file
from mlo.web import create_app
from tests.conftest import make_wav
from tests.test_v11 import _job
from tests.test_v12_auto import _db, _files, _runner, _songs, net, setup  # noqa: F401


def _one(conn, tmp_path):
    p = make_wav(tmp_path / "m" / "a.wav", tags={"artist": "Ana", "title": "Canção", "album": "Disco",
                                                 "tracknumber": "1", "date": "2010"})
    conn.execute("INSERT INTO jobs(id,kind,status,roots,created_at,updated_at) VALUES(1,'scan','completed','[]','','')")
    scan_file(conn, p, 1)
    _job(conn, 1)
    return p


def test_hold_survives_rescan(conn, tmp_path):
    p = _one(conn, tmp_path)
    conn.execute("UPDATE files SET hold='skip', hold_note='x', gone=NULL"); conn.commit()
    conn.execute("INSERT INTO jobs(id,kind,status,roots,created_at,updated_at) VALUES(2,'scan','completed','[]','','')")
    p.write_bytes(p.read_bytes() + b"\0\0")  # muda: força releitura completa
    scan_file(conn, p, 2)
    r = conn.execute("SELECT hold, hold_note FROM files").fetchone()
    assert (r["hold"], r["hold_note"]) == ("skip", "x")


def test_build_plan_skips_hold_and_gone(conn, tmp_path):
    _one(conn, tmp_path)
    dest = str(tmp_path / "dest")
    plan = organize.build_plan(conn, 1, dest, "{artist}/{title}")
    assert plan[0]["status"] == "ok"
    for sets, note, review in (("hold='review'", "Marcada para revisar", True), ("hold='skip'", "Não organizar", None),
                               ("hold=NULL, gone='discard'", "Descartada/apagada", None)):
        conn.execute(f"UPDATE files SET {sets}"); conn.commit()
        it = organize.build_plan(conn, 1, dest, "{artist}/{title}", include_unsure=True)[0]
        assert it["status"] == "skip" and it["note"] == note and it.get("review") == review, (sets, it)


def test_auto_safe_ids_excludes_hold(setup):
    watch, dest, r, org = setup
    _songs(watch)
    scan = r.start_scan([watch]); r.wait(scan, 20); r.wait_scan_idle(scan, 20)
    r.wait(r.start_identify(scan, only_issues=False, fast=False, scope="all"), 30)
    c = _db(r)
    ids = {x[0] for x in c.execute("SELECT id FROM files WHERE job_id=?", (scan,))}
    base = org._safe_ids(scan, ids)
    assert len(base) == 3
    a, b, d = sorted(base)
    with c:
        c.execute("UPDATE files SET hold='review' WHERE id=?", (a,))
        c.execute("UPDATE files SET hold='skip' WHERE id=?", (b,))
        c.execute("UPDATE files SET gone='trash' WHERE id=?", (d,))
    c.close()
    assert org._safe_ids(scan, ids) == set()


def test_auto_skip_stays_put(setup):
    watch, dest, r, org = setup
    _songs(watch)
    scan = r.start_scan([watch]); r.wait(scan, 20)
    c = _db(r)
    with c:
        c.execute("UPDATE files SET hold='skip' WHERE path LIKE '%Bia 1.wav'")
        c.execute("UPDATE files SET hold='review' WHERE path LIKE '%Ana 1.wav'")
    c.close()
    res = org.run_once()
    got = _files(watch)
    assert "Bia/Bia 1.wav" in got and "Bia/Bia 1.lrc" in got          # não organizar: fica parada
    assert "_Revisar/Ana/01 - Ana 1.wav" in got                        # para revisar: vai para _Revisar
    assert "_Revisar/Bia/Bia 2.wav" in got                             # dúvida de sempre
    assert res["moved"] == 2 and res["review"] == 2, res
    assert not any("Ana 1" in g or "Bia 1" in g for g in _files(dest))


@pytest.fixture
def app(tmp_path):
    make_wav(tmp_path / "m" / "a.wav", tags={"artist": "Ana", "title": "A", "album": "D", "tracknumber": "1"})
    make_wav(tmp_path / "m" / "b.wav", tags={"artist": "Ana", "title": "B", "album": "D", "tracknumber": "2"})
    with TestClient(create_app(tmp_path / "data")) as c:
        c.sc = c.app.state.runner.start_scan([tmp_path / "m"])
        c.app.state.runner.wait(c.sc, 20)
        c.db = db.connect(tmp_path / "data" / "library.db")
        yield c
        c.db.close()


def test_hold_route(app):
    ids = [r[0] for r in app.db.execute("SELECT id FROM files")]
    assert len(ids) == 2
    r = app.post(f"/review/{app.sc}/hold", data={"ids": ids, "hold": "review", "note": "falta ano",
                                                  "back": f"/review?job={app.sc}&filter=flagged"},
                 follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/review")
    rows = app.db.execute("SELECT hold, hold_note FROM files").fetchall()
    assert all((x["hold"], x["hold_note"]) == ("review", "falta ano") for x in rows)
    assert app.get(f"/review?job={app.sc}&filter=flagged").text.count("a.wav") >= 1
    assert app.get(f"/review?job={app.sc}&filter=noorg").status_code == 200
    app.post(f"/review/{app.sc}/hold", data={"ids": ids[:1], "hold": "skip", "back": "http://evil"})
    assert app.db.execute("SELECT hold FROM files WHERE id=?", (ids[0],)).fetchone()[0] == "skip"
    r = app.post(f"/review/{app.sc}/hold", data={"ids": ids, "hold": "clear", "back": "http://evil"},
                 follow_redirects=False)
    assert r.headers["location"].startswith("/review")
    assert all(x["hold"] is None and x["hold_note"] is None for x in app.db.execute("SELECT * FROM files"))


def test_auto_parked_files_do_not_start_a_round(setup):
    """Só sobraram arquivos 'não organizar'/descartados na vigiada: a rodada nem começa (nada de buscar online)."""
    watch, dest, r, org = setup
    _songs(watch)
    scan = r.start_scan([watch]); r.wait(scan, 20)
    c = _db(r)
    with c:
        c.execute("UPDATE files SET hold='skip' WHERE path LIKE '%.wav' AND path NOT LIKE '%Ana 1.wav'")
        c.execute("UPDATE files SET gone='discard' WHERE path LIKE '%Ana 1.wav'")
        before = c.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    c.close()
    assert org._run() == {"found": 0}
    c = _db(r)
    assert c.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == before
    assert c.execute("SELECT COUNT(*) FROM auto_runs").fetchone()[0] == 0
    c.close()
