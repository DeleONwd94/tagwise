"""1.2.0.4 proposta A: chega a mesma música sem perda (FLAC/WAV) e a biblioteca tem a versão com perda
(mp3/m4a): a nova entra no lugar e a antiga vai para <vigiada>/_Substituídas (nada é apagado)."""
import pytest

from mlo import db, organize, scanner
from mlo.jobs import JobRunner
from tests.conftest import make_wav

TAGS = {"artist": "Ana", "album": "Disco", "title": "Song", "tracknumber": "1"}


@pytest.fixture
def runner(tmp_path):
    p = tmp_path / "j.db"
    c = db.connect(p); db.migrate(c); c.close()
    return JobRunner(p)


def _setup(runner, tmp_path, old_ext=".mp3"):
    lib = tmp_path / "lib"
    old = lib / "Ana" / "Disco" / f"01 - Song{old_ext}"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"old lossy song")
    make_wav(tmp_path / "in" / "Song.wav", 1, TAGS)
    scan = runner.start_scan([tmp_path / "in"]); runner.wait(scan, 20)
    runner.wait_scan_idle(scan, 20)
    c = db.connect(runner.db_path)
    with c:  # qualidade medida e sem alerta de conversão
        c.execute("UPDATE files SET quality='[]'")
    c.close()
    return lib, old, scan


def _ops(runner, job):
    c = db.connect(runner.db_path)
    try:
        return [dict(r) for r in c.execute("SELECT * FROM operations WHERE job_id=? ORDER BY id", (job,))]
    finally:
        c.close()


def _organize(runner, scan, lib, repl, **kw):
    org = runner.start_organize(scan, str(lib), "artist_album", "move", False, True, lyrics=True,
                                replace_dir=str(repl) if repl else None, **kw)
    runner.wait(org, 30)
    return org


def test_lossless_replaces_lossy_and_old_goes_to_replaced_dir(runner, tmp_path):
    lib, old, scan = _setup(runner, tmp_path)
    repl = tmp_path / "in" / scanner.REPLACED_DIR
    org = _organize(runner, scan, lib, repl)
    assert (lib / "Ana" / "Disco" / "01 - Song.wav").exists()
    assert not old.exists()
    assert (repl / "Ana" / "Disco" / "01 - Song.mp3").read_bytes() == b"old lossy song"
    assert all(o["status"] == "done" for o in _ops(runner, org)), _ops(runner, org)


def test_without_replace_dir_it_still_goes_to_review(runner, tmp_path):
    lib, old, scan = _setup(runner, tmp_path)
    org = _organize(runner, scan, lib, None)
    assert old.exists()
    assert not (lib / "Ana" / "Disco" / "01 - Song.wav").exists()


def test_fake_lossless_does_not_replace(runner, tmp_path):
    lib, old, scan = _setup(runner, tmp_path)
    c = db.connect(runner.db_path)
    with c:
        c.execute("""UPDATE files SET quality='["Possível WAV convertido de MP3 (corte em 16.0 kHz, típico de 128 kbps)"]'""")
    c.close()
    _organize(runner, scan, lib, tmp_path / "in" / scanner.REPLACED_DIR)
    assert old.exists()
    assert not (lib / "Ana" / "Disco" / "01 - Song.wav").exists()


def test_old_stays_when_new_song_fails(runner, tmp_path, monkeypatch):
    lib, old, scan = _setup(runner, tmp_path)
    real = organize.execute_op

    def op(conn, o, row=None, cleanup=True):
        if o["src"].endswith("Song.wav"):
            return "error", "falhou de propósito"
        return real(conn, o, row=row, cleanup=cleanup)
    monkeypatch.setattr(organize, "execute_op", op)
    _organize(runner, scan, lib, tmp_path / "in" / scanner.REPLACED_DIR)
    assert old.exists()


def test_old_lyric_stays_and_incoming_lyric_is_parked(runner, tmp_path):
    lib, old, scan = _setup(runner, tmp_path)
    (old.with_suffix(".lrc")).write_text("old", encoding="utf-8")
    (tmp_path / "in" / "Song.lrc").write_text("new", encoding="utf-8")
    repl = tmp_path / "in" / scanner.REPLACED_DIR
    org = _organize(runner, scan, lib, repl)
    assert (lib / "Ana" / "Disco" / "01 - Song.lrc").read_text(encoding="utf-8") == "old"
    assert not (lib / "Ana" / "Disco" / "01 - Song (2).lrc").exists()
    assert not (tmp_path / "in" / "Song.lrc").exists()
    assert [p for p in repl.rglob("*.lrc")], list(repl.rglob("*"))
    assert all(o["status"] == "done" for o in _ops(runner, org)), _ops(runner, org)


def test_replaced_dir_is_not_scanned(tmp_path):
    make_wav(tmp_path / scanner.REPLACED_DIR / "x.wav", 1, TAGS)
    assert list(scanner.iter_audio_entries([tmp_path])) == []


from tests.test_v12_auto import _files, _runner, net, setup  # noqa: E402,F401  (fixtures da automação)


def test_auto_run_upgrades_lossy_in_library(setup, monkeypatch):
    watch, dest, r, org = setup
    real = r.start_organize

    def measured(*a, **kw):  # no NAS a etapa "Som e qualidade" mede antes; aqui não há decodificador
        c = db.connect(r.db_path)
        with c:
            c.execute("UPDATE files SET quality='[]'")
        c.close()
        return real(*a, **kw)
    monkeypatch.setattr(r, "start_organize", measured)
    old = dest / "Ana" / "Disco" / "01 - Canção 1.mp3"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"old lossy song")
    make_wav(watch / "Ana" / "01 - Ana 1.wav", tags={"artist": "Ana", "title": "Canção 1", "album": "Disco",
                                                     "tracknumber": "1"})
    res = org.run_once()
    assert res["moved"] == 1 and res.get("review", 0) == 0, res
    assert "Ana/Disco/01 - Canção 1.wav" in _files(dest) and not old.exists()
    assert _files(watch) == [f"{scanner.REPLACED_DIR}/Ana/Disco/01 - Canção 1.mp3"]

