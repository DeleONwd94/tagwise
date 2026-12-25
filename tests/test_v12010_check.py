"""v1.2.0.10: varredura da biblioteca (mensal ou à mão)."""
import json
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from mlo import db, librarycheck, settings
from mlo.tags import read_tags
from tests.conftest import make_wav
from tests.test_v11 import make_flac
from tests.test_v12_auto import _files, _runner, net  # noqa: F401


@pytest.fixture
def lib(tmp_path, net):  # noqa: F811
    root = tmp_path / "Storage"
    r = _runner(tmp_path)
    settings.save(tmp_path / "data", {"auto_dest": str(root), "discard_dir": str(tmp_path / "Descarte")})
    k = librarycheck.LibraryCheck(r, tmp_path / "data")
    k.settle = 0
    make_flac(root / "Ana" / "Disco" / "01 - Um.flac", 1, {"artist": "Ana", "title": "Um", "album": "Disco", "tracknumber": "1"})
    make_flac(root / "solta.flac", 1, {"artist": "Ana", "title": "Dois", "album": "Disco", "tracknumber": "2"})
    make_wav(root / "Bia" / "x.wav", tags={"artist": "Bia", "title": "Dúvida", "album": "B"})
    return root, r, k


def run(k, mode="new"):
    k.begin(mode)
    c = k.run_pending()
    assert c["status"] == "done", c
    return c


def wait_apply(k):
    for _ in range(200):
        if not k.applying:
            return
        time.sleep(0.05)
    pytest.fail("não terminou")


def test_schedule():
    d = datetime
    assert librarycheck.slot(d(2026, 12, 25, 10), 1, 2) == d(2026, 12, 1, 2)
    assert librarycheck.slot(d(2027, 1, 1, 1), 1, 2) == d(2026, 12, 1, 2)
    assert librarycheck.next_slot(d(2026, 12, 25, 10), 1, 2) == d(2027, 1, 1, 2)
    assert librarycheck.next_slot(d(2027, 1, 1, 2), 28, 2) == d(2027, 1, 28, 2)


def test_first_after_enabling_is_the_next_hour(lib):
    k = lib[2]
    assert k.next_run() is None
    settings.save(k.data_dir, {"check_enabled": True, "check_hour": 2, "check_since": datetime(2026, 12, 25, 10).timestamp()})
    assert k.next_run() == datetime(2026, 12, 26, 2)


def test_old_ones_only_get_missing_tags_and_wait_for_approval(lib):
    root, r, k = lib
    before = _files(root)
    c = run(k)
    assert _files(root) == before and c["report"]["first"] and c["report"]["organized"] == 0  # nada mudou de lugar
    assert c["report"]["filled"] == 2
    t = read_tags(root / "Ana" / "Disco" / "01 - Um.flac").tags
    assert t["albumartist"] == "Ana" and t["title"] == "Um"
    assert not read_tags(root / "Bia" / "x.wav").tags["albumartist"]  # com dúvida: nem as tags
    moves = c["report"]["lists"]["moves"]
    assert [(m["path"], m["text"].replace("\\", "/")) for m in moves] == [("solta.flac", "Ana/Disco/02 - Dois.flac")]
    assert [d["path"].replace("\\", "/") for d in c["report"]["lists"]["doubt"]] == ["Bia/x.wav"]

    assert k.apply(c["id"], "moves", [moves[0]["id"]], []) == "started"
    wait_apply(k)
    assert "Ana/Disco/02 - Dois.flac" in _files(root) and "solta.flac" not in _files(root)
    assert k.get(c["id"])["report"]["lists"]["moves"] == []
    again = run(k)["report"]  # a movida continua conhecida: nem nova, nem para completar
    assert again["new"] == 0 and again["filled"] == 0 and again["lists"]["moves"] == []


def test_new_ones_are_organized_and_keep_is_remembered(lib):
    root, r, k = lib
    c = run(k)
    i = c["report"]["lists"]["moves"][0]["id"]
    assert k.apply(c["id"], "moves", [i], [i]) == "started"
    wait_apply(k)
    make_wav(root / "chegou.wav", tags={"artist": "Ana", "title": "Três", "album": "Disco", "tracknumber": "3"})
    make_wav(root / "Bia" / "nova.wav", tags={"artist": "Bia", "title": "Outra"})
    c2 = run(k)
    assert c2["report"]["new"] == 2 and c2["report"]["organized"] == 1
    assert "Ana/Disco/03 - Três.wav" in _files(root) and "Bia/nova.wav" in _files(root)
    assert "solta.flac" in _files(root) and c2["report"]["lists"]["moves"] == []
    u = r.start_undo(c2["organize_job"])
    r.wait(u, 20)
    assert "chegou.wav" in _files(root)
    c3 = run(k)
    assert "chegou.wav" in _files(root) and c3["report"]["organized"] == 0  # desfeito fica como está


def test_undo_of_filled_tags_is_respected(lib):
    root, r, k = lib
    c = run(k)
    r.wait(r.start_undo(c["fill_job"]), 20)
    f = root / "Ana" / "Disco" / "01 - Um.flac"
    assert not read_tags(f).tags["albumartist"]
    run(k)
    assert not read_tags(f).tags["albumartist"]


def test_read_all_asks_again_but_keeps_edits(lib, monkeypatch):
    root, r, k = lib
    run(k)
    c = db.connect(r.db_path)
    with c:
        c.execute("UPDATE proposals SET edited=1, title='Meu' WHERE title='Dúvida'")
    asked = []
    from mlo import online
    old = online.find_match
    monkeypatch.setattr(online, "find_match", lambda p, d, fast=False: asked.append(p["title"]) or old(p, d, fast))
    run(k, "new")
    assert asked == []
    run(k, "all")
    assert sorted(asked) == ["Dois", "Um"]
    assert c.execute("SELECT title FROM proposals WHERE edited=1").fetchone()[0] == "Meu"
    c.close()


def test_restart_continues_the_same_step(lib, monkeypatch):
    root, r, k = lib
    from mlo import online
    good = online.reachable
    monkeypatch.setattr(online, "reachable", lambda: False)
    k.begin("new")
    c = k.run_pending()
    assert c["status"] == "running" and c["step"] == "identify" and c["tries"] == 1 and c["message"]
    monkeypatch.setattr(online, "reachable", good)
    r2 = type(r)(r.db_path)
    r2.recover_interrupted()
    k2 = librarycheck.LibraryCheck(r2, k.data_dir)
    done = k2.run_pending()
    assert done["status"] == "done" and done["scan_job"] == c["scan_job"]


def test_missing_library_never_reports(lib):
    root, r, k = lib
    root.rename(root.with_name("fora"))
    k.begin("new")
    c = k.run_pending()
    assert c["status"] == "running" and "acessível" in c["message"]


def test_wrong_name_goes_to_discard_only_when_other_is_confirmed(lib, monkeypatch):
    root, r, k = lib
    c = run(k)
    d = db.connect(r.db_path)
    bia = next(i for i in (x["id"] for x in d.execute("SELECT id FROM files WHERE path LIKE '%x.wav'")))
    um = next(x["id"] for x in d.execute("SELECT id FROM files WHERE path LIKE '%Um.flac'"))
    with d:
        d.execute("UPDATE proposals SET issues=?, online_status='unsure' WHERE file_id=?",
                  (json.dumps(["Nome bate, som não confirma: X", "Mesmo som de: Ana – Um"]), bia))
    rows = {um: {"id": um, "path": str(root / "Ana" / "Disco" / "01 - Um.flac"), "artist": "Ana", "title": "Um"}}
    monkeypatch.setattr(r, "twins", lambda c, s: (rows, {bia: [rows[um]]}))
    chk = {**k.get(c["id"])}
    k._report(chk)
    assert k.get(c["id"])["report"]["lists"]["wrong"] == []  # a outra não foi conferida pelo som
    with d:
        d.execute("UPDATE proposals SET issues='[\"Som confirmado\"]' WHERE file_id=?", (um,))
    k._report(chk)
    w = k.get(c["id"])["report"]["lists"]["wrong"]
    assert [x["id"] for x in w] == [bia] and w[0]["text"].startswith("Ana – Um · ")
    assert k.apply(c["id"], "wrong", [bia], []) == "started"
    wait_apply(k)
    assert (root.parent / "Descarte" / "Bia" / "x.wav").exists() and not (root / "Bia" / "x.wav").exists()
    d.close()


def test_pages(tmp_path, monkeypatch, net):  # noqa: F811
    from mlo import account
    from mlo.web import create_app
    root = tmp_path / "m" / "Storage"
    make_wav(root / "solta.wav", tags={"artist": "Ana", "title": "Dois", "album": "Disco", "tracknumber": "2"})
    monkeypatch.setenv("TAGWISE_SERVER", "1")
    monkeypatch.setenv("TAGWISE_ROOTS", str(tmp_path / "m"))
    monkeypatch.delenv("TAGWISE_HOSTS", raising=False)
    account.create(tmp_path / "data", "dono", "D", "12345678")
    settings.save(tmp_path / "data", {"auto_dest": str(root), "setup_done": True})
    with TestClient(create_app(tmp_path / "data"), client=("192.168.0.10", 5000)) as c:
        c.post("/login", data={"user": "dono", "password": "12345678"})
        c.post("/auto/check/settings", data={"check_enabled": "1", "check_day": "99", "check_hour": "x", "check_mode": "all"})
        s = settings.load(tmp_path / "data")
        assert s["check_enabled"] and (s["check_day"], s["check_hour"], s["check_mode"]) == (28, 2, "all") and s["check_since"]
        assert "Próxima:" in c.get("/auto").text
        assert "cmsg=started" in c.post("/auto/check/start", data={"mode": "new"}, follow_redirects=False).headers["location"]
        for _ in range(200):
            if (c.app.state.check.checks() or [{}])[0].get("status") == "done":
                break
            c.get("/auto")
            time.sleep(0.05)
        page = c.get("/auto/check/1")
        assert page.status_code == 200 and "solta.wav" in page.text and "02 - Dois.wav" in page.text
        r = c.post("/auto/check/1/apply", data={"kind": "tudo"})
        assert r.status_code == 404


def test_crash_loop_stops(lib):
    root, r, k = lib
    k.begin("new")
    k._q("UPDATE library_checks SET step='sound', starts=3")  # caiu 3 vezes no meio desta etapa
    c = k.run_pending()
    assert c["status"] == "failed" and c["message"] == librarycheck.CRASHED and not k.running()
