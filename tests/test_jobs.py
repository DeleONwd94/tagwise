import pytest

from mlo import db
from mlo.jobs import JobRunner
from tests.conftest import make_wav


@pytest.fixture
def runner(tmp_path):
    p = tmp_path / "j.db"
    c = db.connect(p); db.migrate(c); c.close()
    return JobRunner(p)


@pytest.fixture
def music(tmp_path):
    for i in range(5):
        make_wav(tmp_path / "m" / f"{i}.wav", tags={"artist": "A"})
    return tmp_path / "m"


def test_scan_completes(runner, music):
    j = runner.start_scan([music]); runner.wait(j, 10)
    job = runner.get(j)
    assert job["status"] == "completed" and job["done"] == 5 and job["total"] == 5


def test_cancel(runner, music):
    j = runner.start_scan([music]); runner.cancel(j); runner.wait(j, 10)
    job = runner.get(j)
    assert job["status"] in ("cancelled", "completed") and job["done"] <= job["total"]


def test_recover_interrupted(runner):
    c = db.connect(runner.db_path)
    with c:
        j = c.execute("INSERT INTO jobs(kind,status,roots,created_at,updated_at) "
                      "VALUES('scan','running','[]','x','x')").lastrowid
    assert runner.recover_interrupted() == 1
    assert runner.get(j)["status"] == "interrupted"


def test_resume_no_duplicates(runner, music):
    j = runner.start_scan([music]); runner.wait(j, 10)
    runner.resume_interrupted(j); runner.wait(j, 10)
    c = db.connect(runner.db_path)
    assert c.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 5
    assert runner.get(j)["status"] == "completed"


def test_unexpected_error_counted(runner, music, monkeypatch):
    import mlo.jobs as jm
    real = jm.probe
    def boom(entry, known):
        if entry[0].name == "2.wav":
            raise UnicodeEncodeError("utf-8", "x", 0, 1, "surrogate")
        return real(entry, known)
    monkeypatch.setattr(jm, "probe", boom)
    j = runner.start_scan([music]); runner.wait(j, 10)
    job = runner.get(j)
    assert job["status"] == "completed" and job["errors"] == 1 and job["done"] == 5


def test_resume_twice_launches_once(runner, music, monkeypatch):
    import threading, time
    j = runner.start_scan([music]); runner.wait(j, 10)
    gate = threading.Event(); launches = []
    monkeypatch.setattr(runner, "_run", lambda job_id: gate.wait(5))
    orig = runner._launch
    def slow(job_id):
        launches.append(job_id); time.sleep(0.2); orig(job_id)
    monkeypatch.setattr(runner, "_launch", slow)
    ts = [threading.Thread(target=runner.resume_interrupted, args=(j,)) for _ in range(2)]
    [t.start() for t in ts]; [t.join() for t in ts]
    gate.set()
    assert len(launches) == 1
