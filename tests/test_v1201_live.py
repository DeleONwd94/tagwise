import time

from mlo import db
from mlo.jobs import JobRunner
from mlo.live import Live


def test_snapshot_order_running_first_then_recent():
    L = Live()
    L.begin(1, "a", "a.mp3", "audio"); L.finish(1, "a", "Pronta"); time.sleep(0.01)
    L.begin(1, "b", "b.mp3", "audio"); L.finish(1, "b"); time.sleep(0.01)
    L.begin(1, "c", "c.mp3", "audio")
    L.step(1, "c", "sound", "ok", "som 98% compatível")
    s = L.snapshot(1)
    assert [r["key"] for r in s] == ["c", "b", "a"]
    assert s[0]["running"] and not s[1]["running"] and s[2]["verdict"] == "Pronta"
    assert [x["stage"] for x in s[0]["stages"]] == ["audio", "sound"]
    assert s[0]["stages"][1]["text"] == "som 98% compatível"


def test_limits():
    L = Live()
    for i in range(250):
        L.begin(1, i, f"{i}.mp3", "tags"); L.finish(1, i)
    assert len(L.snapshot(1, limit=1000)) == 200
    assert len(L.snapshot(1)) == 50
    for s in range(30):
        L.begin(100 + s, 1, "x", "tags")
    assert L.snapshot(100) == [] and len(L.snapshot(129)) == 1


def test_ok_keeps_rich_text():
    L = Live()
    L.begin(1, "a", "a", "cover"); L.step(1, "a", "cover", "ok", "capa encontrada"); L.step(1, "a", "cover", "ok")
    assert L.snapshot(1)[0]["stages"][0]["text"] == "capa encontrada"


def _runner(tmp_path):
    p = tmp_path / "j.db"
    c = db.connect(p); db.migrate(c); c.close()
    r = JobRunner(p)
    jid = r._create("quality", [])
    r._pause[jid] = __import__("threading").Event(); r._cancel[jid] = __import__("threading").Event()
    from mlo import estimate
    r._timers[jid] = estimate.Timer()
    return r, jid


def test_ploop_registers_begin_and_ok(tmp_path, monkeypatch):
    from mlo import jobs
    L = Live(); monkeypatch.setattr(jobs, "LIVE", L)
    r, jid = _runner(tmp_path)
    items = [{"id": i, "path": f"/m/{i}.mp3"} for i in range(3)]
    c = r._conn()
    assert r._ploop(c, jid, items, lambda it: it["id"], lambda it, res: None, 2, stage="quality", scan=7)
    s = L.snapshot(7)
    assert len(s) == 3 and all(not x["running"] for x in s)
    assert {x["name"] for x in s} == {"0.mp3", "1.mp3", "2.mp3"}
    assert all(x["stages"][0] == {"stage": "quality", "state": "ok", "text": ""} for x in s)


def test_ploop_save_exception_is_bad(tmp_path, monkeypatch):
    from mlo import jobs
    L = Live(); monkeypatch.setattr(jobs, "LIVE", L)
    r, jid = _runner(tmp_path)

    def save(it, res):
        raise RuntimeError("x")
    c = r._conn()
    r._ploop(c, jid, [{"id": 1, "path": "/m/a.mp3"}], lambda it: 1, save, 1, stage="quality", scan=7)
    assert L.snapshot(7)[0]["stages"][0]["state"] == "bad"


def test_ploop_without_stage_records_nothing(tmp_path, monkeypatch):
    from mlo import jobs
    L = Live(); monkeypatch.setattr(jobs, "LIVE", L)
    r, jid = _runner(tmp_path)
    c = r._conn()
    r._ploop(c, jid, [{"id": 1, "path": "/m/a.mp3"}], lambda it: 1, lambda it, res: None, 1)
    assert L.snapshot(0) == [] and L.snapshot(7) == []


def test_real_scan_feeds_live(tmp_path, monkeypatch):
    from mlo import jobs
    from tests.conftest import make_wav
    from mlo import fingerprint
    monkeypatch.setattr(fingerprint, "fpcalc_path", lambda: None)  # sem tarefa de som atrás
    L = Live(); monkeypatch.setattr(jobs, "LIVE", L)
    for i in range(3):
        make_wav(tmp_path / "m" / f"{i}.wav", tags={"artist": "A"})
    p = tmp_path / "j.db"
    c = db.connect(p); db.migrate(c); c.close()
    r = JobRunner(p)
    j = r.start_scan([tmp_path / "m"]); r.wait(j, 20)
    s = L.snapshot(j)
    assert len(s) == 3 and all(x["stages"][0]["stage"] == "tags" and x["stages"][0]["state"] == "ok" for x in s)


def test_step_after_eviction_does_not_resurrect_running():
    L = Live()
    for i in range(250):
        L.begin(1, i, f"{i}.mp3", "tags"); L.finish(1, i)
    L.step(1, 0, "sound", "ok", "x"); L.settle(1, 0, "sound", "ok"); L.finish(1, 0)  # 0 já saiu pelo limite
    L.step(2, "nunca", "sound", "ok")  # análise desconhecida
    assert not any(r["running"] for r in L.snapshot(1, 1000))
    assert all(r["key"] != 0 for r in L.snapshot(1, 1000)) and L.snapshot(2) == []


def test_end_sweeps_running_entries():
    L = Live()
    L.begin(1, "a", "a", "cover"); L.begin(1, "b", "b", "lyrics")
    L.end(1, {"cover"})
    s = {r["key"]: r for r in L.snapshot(1)}
    assert not s["a"]["running"] and s["a"]["stages"][0]["state"] == "skip"
    assert s["b"]["running"]
    L.end(1)
    assert not any(r["running"] for r in L.snapshot(1))


def test_job_end_sweeps_even_when_job_fails(tmp_path, monkeypatch):
    from mlo import jobs
    L = Live(); monkeypatch.setattr(jobs, "LIVE", L)
    r, _ = _runner(tmp_path)
    jid = r._create("quality", [], {"scan_job": 9})
    import threading
    from mlo import estimate
    r._pause[jid] = threading.Event(); r._cancel[jid] = threading.Event(); r._timers[jid] = estimate.Timer()

    def boom(c, job_id, job, params):
        L.begin(9, 1, "a.mp3", "quality")
        raise RuntimeError("x")
    monkeypatch.setattr(r, "_run_quality", boom)
    r._run(jid)
    assert r.get(jid)["status"] == "failed"
    assert not any(x["running"] for x in L.snapshot(9))


def test_tracker_failure_never_breaks_job(tmp_path, monkeypatch):
    from mlo import jobs
    L = Live(); monkeypatch.setattr(jobs, "LIVE", L)

    def bad(*a, **k):
        raise RuntimeError("painel quebrou")
    monkeypatch.setattr(L, "_entry", bad)
    r, jid = _runner(tmp_path)
    c = r._conn()
    assert r._ploop(c, jid, [{"id": 1, "path": "/m/a.mp3"}], lambda it: 1, lambda it, res: None, 1,
                    stage="quality", scan=7)
    assert r.get(jid)["errors"] == 0
    L.begin(1, 1, "x", "tags")  # não levanta


def test_unmapped_job_kind_does_not_sweep_other_jobs(tmp_path, monkeypatch):
    """organize carrega scan_job mas não está no mapa: terminar não pode fechar a capa de outra tarefa."""
    import threading
    from mlo import estimate, jobs
    L = Live(); monkeypatch.setattr(jobs, "LIVE", L)
    r, _ = _runner(tmp_path)
    jid = r._create("organize", [], {"scan_job": 9})
    r._pause[jid] = threading.Event(); r._cancel[jid] = threading.Event(); r._timers[jid] = estimate.Timer()
    L.begin(9, 1, "a.mp3", "cover")
    monkeypatch.setattr(r, "_run_organize", lambda c, j, job, p: True)
    r._run(jid)
    s = L.snapshot(9)[0]
    assert s["running"] and s["stages"][0]["state"] == "run"
    L.end(9, set())
    assert L.snapshot(9)[0]["running"]


def test_keyname_failure_does_not_break_fetch(tmp_path, monkeypatch):
    from mlo import jobs
    L = Live(); monkeypatch.setattr(jobs, "LIVE", L)
    r, jid = _runner(tmp_path)

    def bad(item):
        raise RuntimeError("x")
    c = r._conn()
    assert r._ploop(c, jid, [{"id": 1}], lambda it: 5, lambda it, res: None, 1, stage="quality", scan=7, keyname=bad)
    assert r.get(jid)["errors"] == 0 and r.get(jid)["done"] == 1
