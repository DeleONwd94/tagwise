"""v1.2: uma leitura do áudio por música (som para comparar + impressão do AcoustID juntos)."""
import json
import subprocess
import wave

import numpy as np
import pytest

from mlo import db, fingerprint
from mlo.jobs import JobRunner
from tests.test_v12_mb import _fakes, _proposal, scanned  # noqa: F401  (fixture reutilizada)


def _settle(runner):  # o scan dispara a leitura do som em segundo plano: espera acabar antes de mexer no banco
    for j in runner.list_jobs(100):
        runner.wait(j["id"], 20)


def _wav(path, seconds):
    sr = 11025
    t = np.arange(sr * seconds) / sr
    rng = np.random.default_rng(3)
    x = 0.3 * np.sin(2 * np.pi * (330 + 80 * np.sin(t / 5)) * t) + 0.1 * rng.standard_normal(t.size)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes((x * 20000).astype("<i2").tobytes())


def _fpcalc(path, length, raw):
    cmd = [fingerprint.fpcalc_path(), "-json", "-length", str(length), str(path)]
    if raw:
        cmd.insert(1, "-raw")
    return json.loads(subprocess.run(cmd, capture_output=True).stdout)["fingerprint"]


@pytest.fixture
def need_fpcalc():
    if not fingerprint.fpcalc_path():
        pytest.skip("fpcalc não encontrado")


def test_compress_matches_fpcalc(tmp_path, need_fpcalc):
    p = tmp_path / "t.wav"
    _wav(p, 30)
    raw = _fpcalc(p, 30, True)
    assert len(raw) > 100
    assert fingerprint.compress([x & 0xFFFFFFFF for x in raw]) == _fpcalc(p, 30, False)


def test_compute_all_matches_compute_for_short_file(tmp_path, need_fpcalc):
    p = tmp_path / "t.wav"
    _wav(p, 20)
    dur, fp, raw = fingerprint.compute_all(p)
    assert (dur, fp) == fingerprint.compute(p)
    assert len(raw) % 4 == 0 and len(raw) > 0


def test_items_per_120s_prefix(tmp_path, need_fpcalc):
    p = tmp_path / "long.wav"
    _wav(p, 130)
    full = _fpcalc(p, 0, True)
    assert len(_fpcalc(p, 120, True)) == fingerprint.ITEMS_PER_120S
    assert fingerprint.compute_all(p)[1] == fingerprint.compress([x & 0xFFFFFFFF for x in _fpcalc(p, 120, True)])
    assert len(full) > fingerprint.ITEMS_PER_120S


def test_compute_all_single_run(tmp_path, monkeypatch):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"duration": 200.5, "fingerprint": [1, -2, 3]}).encode(), b"")
    monkeypatch.setattr(fingerprint, "fpcalc_path", lambda: "fpcalc")
    monkeypatch.setattr(subprocess, "run", run)
    dur, fp, raw = fingerprint.compute_all(tmp_path / "x.mp3")
    assert len(calls) == 1 and "-raw" in calls[0]
    assert dur == 200.5
    assert np.frombuffer(raw, np.uint32).tolist() == [1, 0xFFFFFFFE, 3]
    assert fp == fingerprint.compress([1, 0xFFFFFFFE, 3])


def test_compress_header():
    assert fingerprint.compress([]) == "AQAAAA"


def test_fingerprint_reuses_stored_sound(scanned, monkeypatch):  # noqa: F811
    runner, scan = scanned
    _settle(runner)
    _fakes(monkeypatch)
    sound = np.arange(1, 50, dtype=np.uint32).tobytes()
    c = db.connect(runner.db_path)
    c.execute("UPDATE files SET sound=?, duration=?", (sound, 123.0)); c.commit(); c.close()

    def boom(*a, **k):
        raise AssertionError("não deveria ler o áudio")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(fingerprint, "compute_all", boom)
    seen = []
    monkeypatch.setattr(fingerprint, "lookup_many", lambda items, key=None: seen.append(items) or [None] * len(items))
    j = runner.start_simple("fingerprint", scan); runner.wait(j, 20)
    assert runner.get(j)["status"] == "completed"
    assert seen == [[(123.0, fingerprint.compress(np.arange(1, 50, dtype=np.uint32)))]]


def test_fingerprint_stores_sound_when_missing(scanned, monkeypatch):  # noqa: F811
    runner, scan = scanned
    _settle(runner)
    c = db.connect(runner.db_path)
    c.execute("UPDATE files SET sound=NULL"); c.commit(); c.close()
    _fakes(monkeypatch)
    monkeypatch.setattr(fingerprint, "compute_all", lambda path: (228.0, "fp-x", b"\x01\x00\x00\x00"))
    j = runner.start_simple("fingerprint", scan); runner.wait(j, 20)
    c = db.connect(runner.db_path)
    try:
        assert c.execute("SELECT sound FROM files").fetchone()[0] == b"\x01\x00\x00\x00"
    finally:
        c.close()


def test_fingerprint_without_duration_reads_audio(scanned, monkeypatch):  # noqa: F811
    runner, scan = scanned
    _settle(runner)
    _fakes(monkeypatch)
    c = db.connect(runner.db_path)
    c.execute("UPDATE files SET sound=?, duration=NULL", (np.arange(1, 50, dtype=np.uint32).tobytes(),))
    c.commit(); c.close()
    monkeypatch.setattr(fingerprint, "compute_all", lambda path: (228.0, "fp-real", b"\x01\x00\x00\x00"))
    seen = []
    monkeypatch.setattr(fingerprint, "lookup_many", lambda items, key=None: seen.append(items) or [None] * len(items))
    j = runner.start_simple("fingerprint", scan); runner.wait(j, 20)
    assert seen == [[(228.0, "fp-real")]]
