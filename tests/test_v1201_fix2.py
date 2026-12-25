"""v1.2.0.1, rodada de correções 2: junções/links na lixeira, pastas protegidas, volume montado, desligamento."""
import json
import os
import subprocess
import threading

import pytest

from mlo import discard, settings
from tests.conftest import make_wav
from tests.test_v1201_discard import app, _set  # noqa: F401
from tests.test_v1201_fix1 import fresh_app  # noqa: F401


def _trash(tmp_path):
    t = tmp_path / "lixeira"
    discard.mark_trash(t)
    return t


@pytest.mark.skipif(os.name != "nt", reason="junção só no Windows")
def test_empty_trash_never_follows_junction(tmp_path):
    lib = tmp_path / "lib"
    make_wav(lib / "sub" / "song.mp3")
    (lib / "top.wav").write_bytes(b"1")
    t = _trash(tmp_path)
    (t / "lixo.bin").write_bytes(b"1")
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(t / "link"), str(lib)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert discard.trash_usage(t) == (1, 1)  # não conta o que está atrás da junção
    assert discard.empty_trash(t, protected=[lib]) == 1
    assert (lib / "sub" / "song.mp3").exists() and (lib / "top.wav").exists()
    assert not (t / "link").exists() and not (t / "lixo.bin").exists() and (t / discard.MARKER).exists()


def test_empty_trash_never_follows_symlink(tmp_path):
    lib = tmp_path / "lib"
    make_wav(lib / "song.mp3")
    t = _trash(tmp_path)
    try:
        os.symlink(lib, t / "link", target_is_directory=True)
        os.symlink(lib / "song.mp3", t / "flink")
    except (OSError, NotImplementedError):
        pytest.skip("sem permissão para links simbólicos")
    discard.empty_trash(t)
    assert (lib / "song.mp3").exists()
    assert not os.path.lexists(t / "link") and not os.path.lexists(t / "flink")


def test_marker_only_special_at_top(tmp_path):
    t = _trash(tmp_path)
    (t / "x").mkdir()
    (t / "x" / discard.MARKER).write_text("y")
    assert discard.trash_usage(t) == (1, 1)
    assert discard.empty_trash(t) == 1
    assert not (t / "x").exists() and (t / discard.MARKER).exists()


def test_drive_type_uses_volume_root():
    import inspect
    assert "GetVolumePathNameW" in inspect.getsource(discard.drive_type)
    if os.name == "nt":
        assert discard.drive_type(os.getcwd()) in (2, 3, 4, 5, 6)


def test_protected_includes_default_dest_and_organize_roots(app):
    s = app.app.state.data_dir
    dest, org = app.tmp / "Biblioteca", app.tmp / "Organizada"
    settings.save(s, {"default_dest": str(dest)})
    app.db.execute("INSERT INTO jobs(kind,status,roots,params,created_at,updated_at) VALUES('organize','completed',?,?,'','')",
                   (json.dumps([str(org)]), json.dumps({"scan_job": app.sc})))
    app.db.commit()
    for bad in (dest, org, dest / "x", app.tmp):
        for k in ("trash_dir", "discard_dir"):
            assert app.post("/settings/folders", data={k: str(bad)}).status_code == 400, (k, bad)


def test_move_to_jobs_do_not_protect_their_destination(app):
    d = app.tmp / "d"
    _set(app, discard_dir=str(d))
    app.db.execute("INSERT INTO jobs(kind,status,roots,params,created_at,updated_at) VALUES('organize','completed',?,?,'','')",
                   (json.dumps([str(d)]), json.dumps({"scan_job": app.sc, "move_to": True})))
    app.db.commit()
    assert app.post("/settings/folders", data={"discard_dir": str(d)}).status_code == 200


def test_refuses_folder_with_live_library_files_even_without_jobs(app):
    lib = app.tmp / "biblio"
    (lib / "Ana").mkdir(parents=True)
    app.db.execute("INSERT INTO files(path,size,mtime,job_id) VALUES(?,1,1,?)", (str(lib / "Ana" / "z.wav"), app.sc))
    app.db.execute("DELETE FROM jobs WHERE kind='organize'")
    app.db.commit()
    assert app.post("/settings/folders", data={"trash_dir": str(lib)}).status_code == 400
    assert app.post("/settings/folders", data={"discard_dir": str(lib / "Ana")}).status_code == 400
    # já salva à mão: esvaziar também recusa
    discard.mark_trash(lib)
    (lib / "Ana" / "z.wav").write_bytes(b"1")
    _set(app, trash_dir=str(lib))
    r = app.post("/settings/trash/empty", data={"confirm": "1"})
    assert r.status_code == 400 and (lib / "Ana" / "z.wav").exists()


def test_fresh_interrupted_by_shutdown_does_not_fall_back(fresh_app, monkeypatch):
    from mlo.jobs import JobRunner
    monkeypatch.setattr(JobRunner, "_run_identify", lambda self, c, j, job, p: False)  # parou sem status final
    jid = fresh_app.r.start_fresh(fresh_app.sc, {fresh_app.fid})
    fresh_app.r._threads[jid].join(15)
    assert fresh_app.r.get(jid)["status"] not in ("failed", "cancelled", "completed")
    assert fresh_app.db.execute("SELECT fresh FROM files").fetchone()[0] == 1  # continua para retomar
