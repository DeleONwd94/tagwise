"""v1.2: organização automática da pasta vigiada (_MOVER): só o que o Tagwise tem certeza vai para a
biblioteca; o resto vai para <vigiada>/_Revisar."""
import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from mlo import auto, db, fingerprint, mb, online, scanner, settings
from mlo.jobs import JobRunner
from tests.conftest import make_wav

SAFE = {"artist": "Ana", "album": "Disco", "confidence": 100, "online_status": "found", "source": "deezer",
        "dup_of": None, "edited": 0, "issues": '["Confirmado em 2 fontes (Deezer + iTunes)"]'}


@pytest.mark.parametrize("change,ok", [
    ({}, True),
    ({"confidence": 90}, True),
    ({"confidence": 89}, False),
    ({"online_status": "unsure"}, False),
    ({"source": "local"}, False),
    ({"source": None}, False),
    ({"dup_of": 7}, False),
    ({"edited": 1}, True),
    ({"edited": 1, "source": "local"}, False),
    ({"source": "acoustid", "online_status": None}, True),
    # só o nome, numa fonte, sem conferir o som: não é certeza
    ({"confidence": 90, "issues": '["Confirmado no Deezer"]'}, False),
    ({"confidence": 90, "issues": '["Confirmado no Deezer", "Som não conferido (sem prévia)"]'}, False),
    ({"confidence": 90, "source": "musicbrainz", "issues": '["Confirmado no MusicBrainz"]'}, False),
    ({"issues": None}, False),
    # nome + som conferido com a prévia: certeza
    ({"issues": '["Confirmado no Deezer", "Som confirmado"]'}, True),
    # pelo ID do MusicBrainz: sem diferenças vale; com "Online diz" o usuário decide
    ({"source": "musicbrainz", "issues": '["Confirmado pelo ID do MusicBrainz"]'}, True),
    ({"source": "musicbrainz", "confidence": 90,
      "issues": '["Confirmado pelo ID do MusicBrainz", "Online diz: título “X” (pelo ID do MusicBrainz)"]'}, False),
    ({"issues": '["Confirmado em 2 fontes (Deezer + iTunes)", "Online diz: ano 1999"]'}, False),
    ({"issues": '["Confirmado em 2 fontes (Deezer + iTunes)", "Pelo som (AcoustID) parece: Bia – X"]'}, False),
    # sem tags, reconhecida pelo som (AcoustID)
    ({"source": "acoustid", "confidence": 90, "issues": '["Confirmado no AcoustID"]'}, True),
    ({"source": "acoustid", "issues": ["Confirmado no AcoustID"]}, True),
])
def test_is_safe_rules(change, ok):
    assert auto.is_safe({**SAFE, **change}) is ok


def _runner(tmp_path):
    dbp = tmp_path / "data" / "library.db"
    dbp.parent.mkdir(parents=True, exist_ok=True)
    c = db.connect(dbp); db.migrate(c); c.close()
    return JobRunner(dbp)


def _db(r):
    return db.connect(r.db_path)


@pytest.fixture
def net(monkeypatch):
    """Sem rede: "Ana" é achada com certeza; "Bia" tem o nome igual mas o som não confirma."""
    monkeypatch.setattr(online, "reachable", lambda: True)
    monkeypatch.setattr(fingerprint, "fpcalc_path", lambda: None)

    def fm(p, d, fast=False):
        if p.get("artist") == "Bia":
            raise online.SoundMismatch({"artist": "Bia", "title": p["title"], "source": "deezer"})
        return "deezer", {"artist": p["artist"], "title": p["title"], "album": "Disco", "tracknumber": p.get("tracknumber")}, ["itunes"]
    monkeypatch.setattr(online, "find_match", fm)
    monkeypatch.setattr(fingerprint, "compute_all", lambda path: (1.0, "fp", None))
    monkeypatch.setattr(fingerprint, "lookup_many", lambda items, key=None: [None] * len(items))
    monkeypatch.setattr(mb, "by_mbid", lambda rows, step=None: {})
    monkeypatch.setattr(mb, "recordings", lambda rids: {})


@pytest.fixture
def setup(tmp_path, net):
    watch, dest = tmp_path / "_MOVER", tmp_path / "Storage"
    watch.mkdir()
    r = _runner(tmp_path)
    settings.save(tmp_path / "data", {"auto_enabled": True, "auto_watch": str(watch), "auto_dest": str(dest)})
    org = auto.AutoOrganizer(r, tmp_path / "data")
    org.min_age = -1  # o relógio do Windows pode estar uma fração de ms atrás da data do arquivo
    return watch, dest, r, org


def _songs(watch):
    for i in (1, 2, 3):
        make_wav(watch / "Ana" / f"0{i} - Ana {i}.wav", tags={"artist": "Ana", "title": f"Canção {i}", "album": "Disco", "tracknumber": str(i)})
    (watch / "Ana" / "01 - Ana 1.lrc").write_text("[00:01]oi", encoding="utf-8")
    for i in (1, 2):
        make_wav(watch / "Bia" / f"Bia {i}.wav", tags={"artist": "Bia", "title": f"Dúvida {i}"})
    (watch / "Bia" / "Bia 1.lrc").write_text("[00:01]la", encoding="utf-8")


def _files(root):
    return sorted(str(p.relative_to(root)).replace(os.sep, "/") for p in root.rglob("*") if p.is_file())


def test_auto_run_moves_safe_and_reviews_rest(setup):
    watch, dest, r, org = setup
    _songs(watch)
    res = org.run_once()
    assert res["found"] == 5 and res["moved"] == 3 and res["review"] == 2, res
    got = _files(dest)
    assert "Ana/Disco/01 - Canção 1.wav" in got and "Ana/Disco/01 - Canção 1.lrc" in got
    assert "Ana/Disco/02 - Canção 2.wav" in got and "Ana/Disco/03 - Canção 3.wav" in got
    assert not any("Bia" in g for g in got)
    assert _files(watch) == ["_Revisar/Bia/Bia 1.lrc", "_Revisar/Bia/Bia 1.wav", "_Revisar/Bia/Bia 2.wav"]
    c = _db(r)
    row = dict(c.execute("SELECT * FROM auto_runs").fetchone())
    c.close()
    assert row["found"] == 5 and row["moved"] == 3 and row["review"] == 2 and row["finished_at"]
    assert r.get(row["organize_job"])["kind"] == "organize" and r.get(row["review_job"])["kind"] == "organize"
    assert row["scan_job"] and r.get(row["scan_job"])["kind"] == "scan"


def test_auto_run_undo(setup):
    watch, dest, r, org = setup
    _songs(watch)
    res = org.run_once()
    und = r.start_undo(res["organize_job"]); r.wait(und, 20)
    und2 = r.start_undo(res["review_job"]); r.wait(und2, 20)
    assert "Ana/01 - Ana 1.wav" in _files(watch) and "Ana/01 - Ana 1.lrc" in _files(watch)
    assert "Bia/Bia 1.wav" in _files(watch) and not any(f.startswith("_Revisar/") for f in _files(watch))
    assert dest.is_dir() and not any(f.endswith(".wav") for f in _files(dest))  # a biblioteca fica
    assert watch.is_dir() and (watch / scanner.REVIEW_DIR).is_dir()


def test_undo_of_auto_run_not_redone(setup):
    """Desfazer a organização de uma rodada: a próxima rodada manda as músicas para _Revisar (não as leva
    de volta para a biblioteca com a mesma identificação)."""
    watch, dest, r, org = setup
    _songs(watch)
    res = org.run_once()
    und = r.start_undo(res["organize_job"]); r.wait(und, 20)
    c = _db(r)
    rows = [dict(x) for x in c.execute("SELECT p.* FROM proposals p JOIN files f ON f.id=p.file_id "
                                       "WHERE f.path LIKE ?", (f"%{os.sep}Ana{os.sep}%",))]
    c.close()
    assert len(rows) == 3 and all(x["online_status"] == "unsure" for x in rows)
    assert not any(auto.is_safe(x) for x in rows)
    res2 = org.run_once()
    assert res2["moved"] == 0 and res2["review"] == 3, res2
    assert "_Revisar/Ana/01 - Ana 1.wav" in _files(watch)


def test_manual_undo_keeps_status(tmp_path, net):
    """Desfazer uma organização feita à mão continua como antes (não marca nada)."""
    src, dest = tmp_path / "src", tmp_path / "dest"
    make_wav(src / "a.wav", tags={"artist": "Ana", "title": "Canção 1", "album": "Disco", "tracknumber": "1"})
    r = _runner(tmp_path)
    scan = r.start_scan([src]); r.wait(scan, 20); r.wait_scan_idle(scan, 20)
    r.wait(r.start_identify(scan, only_issues=False, fast=False, scope="all"), 20)
    org = r.start_organize(scan, str(dest), settings.DEFAULTS["auto_pattern"], "move", True, True)
    r.wait(org, 20)
    r.wait(r.start_undo(org), 20)
    c = _db(r)
    st = c.execute("SELECT online_status FROM proposals").fetchone()[0]
    c.close()
    assert st == "found" and (src / "a.wav").exists()


def test_auto_cleanup_never_leaves_watch_folder(tmp_path, net):
    """Vigiada dentro da pasta de outro app (ex.: Aurral/_MOVER). Mover tudo não pode apagar a _MOVER nem a Aurral."""
    watch, dest = tmp_path / "Aurral" / "_MOVER", tmp_path / "Storage"
    for i in (1, 2):
        make_wav(watch / "Ana" / "Disco" / f"0{i}.wav",
                 tags={"artist": "Ana", "title": f"Canção {i}", "album": "Disco", "tracknumber": str(i)})
    r = _runner(tmp_path)
    settings.save(tmp_path / "data", {"auto_enabled": True, "auto_watch": str(watch), "auto_dest": str(dest)})
    org = auto.AutoOrganizer(r, tmp_path / "data")
    org.min_age = -1  # o relógio do Windows pode estar uma fração de ms atrás da data do arquivo
    res = org.run_once()
    assert res["moved"] == 2 and res["review"] == 0, res
    assert watch.is_dir() and (tmp_path / "Aurral").is_dir()
    assert not (watch / "Ana").exists()  # dentro dela, sim, as pastas vazias somem
    und = r.start_undo(res["organize_job"]); r.wait(und, 20)
    assert _files(watch) == ["Ana/Disco/01.wav", "Ana/Disco/02.wav"] and dest.is_dir()


def test_auto_timeout_while_waiting_organizes_nothing(setup, monkeypatch):
    watch, dest, r, org = setup
    _songs(watch)
    org.timeout = 4
    calls = []

    def idle(self, scan, timeout=None):  # a 2ª espera (capas e letras) é a que estoura o tempo
        calls.append(1)
        if len(calls) == 2:
            time.sleep(timeout or 0)
    monkeypatch.setattr(JobRunner, "wait_scan_idle", idle)
    res = org.run_once()
    assert res["message"] == auto.TIMEOUT_MSG and "organize_job" not in res and "review_job" not in res
    assert len(_files(watch)) == 7 and not dest.exists()


def test_move_to_takes_lyrics_any_case(tmp_path):
    src = tmp_path / "_MOVER"
    make_wav(src / "Bia" / "Bia 1.wav", tags={"artist": "Bia", "title": "Dúvida 1"})
    (src / "Bia" / "Bia 1.LRC").write_text("[00:01]la", encoding="utf-8")
    r = _runner(tmp_path)
    scan = r.start_scan([src]); r.wait(scan, 10)
    job = r.start_move_to(scan, {1}, str(src / "_Revisar")); r.wait(job, 10)
    assert _files(src) == ["_Revisar/Bia/Bia 1.LRC", "_Revisar/Bia/Bia 1.wav"]


def test_auto_skips_fresh_files(setup):
    watch, dest, r, org = setup
    org.min_age = 1
    make_wav(watch / "Ana" / "01 - Ana 1.wav", tags={"artist": "Ana", "title": "Canção 1", "album": "Disco", "tracknumber": "1"})
    make_wav(watch / "Bia" / "Bia 1.wav", tags={"artist": "Bia", "title": "Dúvida 1"})
    time.sleep(1.5)
    make_wav(watch / "Ana" / "02 - Ana 2.wav", tags={"artist": "Ana", "title": "Canção 2", "album": "Disco", "tracknumber": "2"})
    make_wav(watch / "Bia" / "Bia 2.wav", tags={"artist": "Bia", "title": "Dúvida 2"})
    assert [p.name for p in auto.stable_files(watch, 1)] == ["01 - Ana 1.wav", "Bia 1.wav"]
    res = org.run_once()
    assert res["moved"] == 1 and res["review"] == 1, res
    assert _files(dest) == ["Ana/Disco/01 - Canção 1.wav"]
    # as novas (ainda chegando) ficam onde estão, nem na biblioteca nem na revisão
    assert _files(watch) == ["Ana/02 - Ana 2.wav", "Bia/Bia 2.wav", "_Revisar/Bia/Bia 1.wav"]


def test_auto_nothing_to_do(setup, tmp_path):
    watch, dest, r, org = setup
    assert org.run_once() == {"found": 0}
    org.min_age = 3600
    make_wav(watch / "nova.wav", tags={"artist": "Ana", "title": "Nova"})
    assert org.run_once() == {"found": 0}
    watch.rename(tmp_path / "outro")  # outro app apaga a _MOVER vazia: sem erro, sem tarefa
    assert auto.stable_files(watch) == []
    org.min_age = -1  # o relógio do Windows pode estar uma fração de ms atrás da data do arquivo
    assert org.run_once() == {"found": 0}
    assert r.list_jobs() == []
    c = _db(r)
    assert c.execute("SELECT COUNT(*) FROM auto_runs").fetchone()[0] == 0
    c.close()


def test_revisar_not_rescanned(setup):
    watch, dest, r, org = setup
    make_wav(watch / "_Revisar" / "Bia" / "Bia 1.wav", tags={"artist": "Bia", "title": "Dúvida 1"})
    make_wav(watch / "_Duplicadas" / "x.wav", tags={"artist": "Ana", "title": "X"})
    assert auto.stable_files(watch, 0) == []
    assert list(scanner.iter_audio_files([watch])) == []
    assert org.run_once() == {"found": 0}
    _songs(watch)
    res = org.run_once()
    assert res["found"] == 5 and res["review"] == 2
    assert r.get(res["scan_job"])["total"] == 5
    assert _files(watch).count("_Revisar/Bia/Bia 1.wav") == 1 and "_Revisar/Bia/Bia 1 (2).wav" in _files(watch)


def test_auto_one_run_at_a_time_and_errors_recorded(setup, monkeypatch):
    watch, dest, r, org = setup
    _songs(watch)
    assert org._run_lock.acquire()
    try:
        assert org.run_once().get("busy")
    finally:
        org._run_lock.release()
    monkeypatch.setattr(JobRunner, "start_identify", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("falhou")))
    res = org.run_once()
    assert "falhou" in res["message"]
    c = _db(r)
    row = c.execute("SELECT * FROM auto_runs").fetchone()
    c.close()
    assert "falhou" in row["message"] and row["finished_at"]
    assert len(_files(watch)) == 7  # nada saiu do lugar


def test_wait_returns_job_and_times_out(tmp_path):
    r = _runner(tmp_path)
    jid = r._create("scan", [])
    t0 = time.monotonic()
    assert r.wait(jid, 0.5)["status"] == "queued" and time.monotonic() - t0 < 5


# ---------- tela e configurações ----------
@pytest.fixture
def server(monkeypatch, tmp_path):
    music = tmp_path / "music"
    (music / "_MOVER").mkdir(parents=True)
    monkeypatch.setenv("TAGWISE_SERVER", "1")
    monkeypatch.setenv("TAGWISE_ROOTS", str(music))
    monkeypatch.delenv("TAGWISE_PASSWORD", raising=False)
    monkeypatch.delenv("TAGWISE_HOSTS", raising=False)
    monkeypatch.setattr(auto, "TICK", 0.05)
    return music


def test_auto_page_and_settings(server, tmp_path, monkeypatch):
    from mlo import account
    from mlo.web import create_app
    account.create(tmp_path / "data", "dono", "D", "12345678")
    with TestClient(create_app(tmp_path / "data"), client=("192.168.0.10", 5000)) as c:
        c.post("/login", data={"user": "dono", "password": "12345678"})
        assert c.app.state.auto is not None and c.app.state.auto._thread.is_alive()
        assert 'href="/auto"' in c.get("/").text and 'name="auto_watch"' in c.get("/settings").text
        page = c.get("/auto")
        assert page.status_code == 200 and "Rodar agora" in page.text and "Nenhuma rodada" in page.text
        d = db.connect(c.app.state.db_path)
        with d:
            d.execute("INSERT INTO auto_runs(started_at, finished_at, scan_job, organize_job, review_job, found, moved, "
                      "review, message) VALUES('2026-12-15T13:00:00+00:00', '2026-12-15T13:05:00+00:00', 1, 2, 3, 5, 3, 2, "
                      "'Tempo esgotado esperando as tarefas. A próxima rodada continua de onde parou.')")
        d.close()
        page = c.get("/auto").text
        assert 'href="/jobs/2"' in page and 'href="/jobs/3"' in page and "Tempo esgotado" in page
        bad = c.post("/settings", data={"auto_watch": str(tmp_path / "fora"), "auto_dest": "", "auto_interval": "5"})
        assert bad.status_code == 400
        ok = c.post("/settings", data={"auto_enabled": "1", "auto_watch": str(server / "_MOVER"),
                                       "auto_dest": str(server / "Storage"), "auto_interval": "0",
                                       "auto_pattern": "nada"}, follow_redirects=False)
        assert ok.status_code == 303
        s = settings.load(tmp_path / "data")
        assert s["auto_enabled"] and s["auto_interval"] == 1 and s["auto_pattern"] == "artist_album"
        assert s["auto_watch"] == str(server / "_MOVER")
        runs = []
        monkeypatch.setattr(auto.AutoOrganizer, "run_once", lambda self: runs.append(1) or {"found": 0})
        r = c.post("/auto/run-now", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/auto")
        for _ in range(100):
            if runs:
                break
            time.sleep(0.05)
        assert runs
        auto_obj = c.app.state.auto
    assert not auto_obj._thread.is_alive() or auto_obj._stop.is_set()


def test_desktop_has_no_auto(monkeypatch, tmp_path):
    monkeypatch.delenv("TAGWISE_SERVER", raising=False)
    from mlo.web import create_app
    with TestClient(create_app(tmp_path / "data")) as c:
        assert c.app.state.auto is None
        assert 'href="/auto"' not in c.get("/").text and 'name="auto_watch"' not in c.get("/settings").text
        assert c.get("/auto").status_code == 404
