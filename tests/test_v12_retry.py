import httpx
import pytest

from mlo import db, fingerprint, online
from mlo.jobs import JobRunner
from tests.conftest import make_wav


def _status(code):
    req = httpx.Request("GET", "http://x")
    return httpx.HTTPStatusError("x", request=req, response=httpx.Response(code, request=req))


@pytest.fixture
def sleeps(monkeypatch):
    got = []
    monkeypatch.setattr(online, "_sleep", got.append)
    return got


def test_retrying_recovers(sleeps):
    calls = []

    def fn():
        calls.append(1)
        if len(calls) < 3:
            raise _status(503)
        return "ok"

    assert online.retrying(fn) == "ok"
    assert sleeps == [2, 5]


def test_retrying_gives_up(sleeps):
    calls = []

    def fn():
        calls.append(1)
        raise httpx.ConnectTimeout("t")

    with pytest.raises(httpx.TransportError):
        online.retrying(fn)
    assert len(calls) == 3 and sleeps == [2, 5]


def test_retrying_no_retry_on_404(sleeps):
    calls = []

    def fn():
        calls.append(1)
        raise _status(404)

    with pytest.raises(httpx.HTTPStatusError):
        online.retrying(fn)
    assert len(calls) == 1 and sleeps == []


def test_find_match_retries_source(sleeps, monkeypatch):
    calls = []

    def flaky(prop, dur):
        calls.append(1)
        if len(calls) == 1:
            raise _status(503)
        return None

    monkeypatch.setattr(online, "best_match", flaky)
    monkeypatch.setattr(online, "active_sources", lambda: ["deezer"])
    assert online.find_match({"artist": "A", "title": "T"}, 100) is None
    assert len(calls) == 2 and sleeps == [2]


def test_lookup_many_keeps_other_chunks(sleeps, monkeypatch):
    n = []

    def post(data, key):
        n.append(1)
        if len(n) in (2, 3, 4):  # o 2º lote falha em todas as tentativas
            raise httpx.ConnectError("x")
        return {"results": [{"score": 1.0, "recordings": [
            {"id": f"r{len(n)}", "title": "T", "duration": 100}]}]}

    monkeypatch.setattr(fingerprint, "_post", post)
    out = fingerprint.lookup_many([(100, "a"), (100, "b"), (100, "c")])
    assert out[0] and out[1] is None and out[2]


def test_lookup_many_config_error_raises(sleeps, monkeypatch):
    def post(data, key):
        raise ValueError("invalid API key")

    monkeypatch.setattr(fingerprint, "_post", post)
    with pytest.raises(ValueError):
        fingerprint.lookup_many([(100, "a")])


def test_identify_reruns_failed(tmp_path, monkeypatch):
    p = tmp_path / "j.db"
    c = db.connect(p); db.migrate(c); c.close()
    runner = JobRunner(p)
    for i in range(3):
        make_wav(tmp_path / "m" / f"{i}.wav", tags={"artist": "A", "title": f"T{i}"})
    j = runner.start_scan([tmp_path / "m"]); runner.wait(j, 10)
    seen = set()

    def fake(prop, dur, fast=False):
        if prop["file_id"] not in seen:
            seen.add(prop["file_id"])
            raise online.SearchError("sem resposta de Deezer")
        return None

    monkeypatch.setattr(online, "find_match", fake)
    monkeypatch.setattr(online, "reachable", lambda: True)
    i = runner.start_identify(j, scope="missing"); runner.wait(i, 20)
    job = runner.get(i)
    assert job["status"] == "completed", job
    assert "não puderam ser pesquisadas" not in job["message"]
    c = db.connect(p)
    assert c.execute("SELECT COUNT(*) FROM proposals WHERE online_status='failed'").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM proposals WHERE online_status='notfound'").fetchone()[0] == 3
