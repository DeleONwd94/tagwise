"""1.2.0.7: _Revisar e _Substituídas podem ficar fora da pasta vigiada (configuração "auto_hold").
Motivo: o Aurral apaga mp3/m4a de dentro da pasta dele quando acha versão melhor (troca por qualidade),
e a pasta vigiada (_MOVER) fica dentro do Aurral."""
from fastapi.testclient import TestClient

from mlo import auto, db, scanner, settings
from tests.conftest import make_wav
from tests.test_v12_auto import _files, _runner, _songs, net, server, setup  # noqa: F401


def _hold(tmp_path, **extra):
    hold = tmp_path / "espera"
    s = settings.load(tmp_path / "data")
    settings.save(tmp_path / "data", {**s, "auto_hold": str(hold), **extra})
    return hold


def test_review_goes_to_hold_folder(setup, tmp_path):
    watch, dest, r, org = setup
    hold = _hold(tmp_path)
    _songs(watch)
    res = org.run_once()
    assert res["moved"] == 3 and res["review"] == 2, res
    assert _files(watch) == []
    assert _files(hold) == ["_Revisar/Bia/Bia 1.lrc", "_Revisar/Bia/Bia 1.wav", "_Revisar/Bia/Bia 2.wav"]


def test_replaced_goes_to_hold_folder(setup, tmp_path, monkeypatch):
    watch, dest, r, org = setup
    hold = _hold(tmp_path)
    old = dest / "Ana" / "Disco" / "01 - Canção 1.mp3"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"old lossy song")
    make_wav(watch / "Ana" / "01 - Ana 1.wav", tags={"artist": "Ana", "title": "Canção 1", "album": "Disco",
                                                     "tracknumber": "1"})
    real = r.start_organize

    def measured(*a, **kw):
        c = db.connect(r.db_path)
        with c:
            c.execute("UPDATE files SET quality='[]'")
        c.close()
        return real(*a, **kw)
    monkeypatch.setattr(r, "start_organize", measured)
    res = org.run_once()
    assert res["moved"] == 1, res
    assert _files(hold) == [f"{scanner.REPLACED_DIR}/Ana/Disco/01 - Canção 1.mp3"]
    assert _files(watch) == []


def test_empty_hold_keeps_old_place(setup, tmp_path):
    watch, dest, r, org = setup
    _hold(tmp_path, auto_hold="")
    _songs(watch)
    org.run_once()
    assert _files(watch) == ["_Revisar/Bia/Bia 1.lrc", "_Revisar/Bia/Bia 1.wav", "_Revisar/Bia/Bia 2.wav"]


def test_hold_inside_library_is_refused(setup, tmp_path):
    watch, dest, r, org = setup
    _hold(tmp_path, auto_hold=str(dest / "espera"))
    _songs(watch)
    res = org.run_once()
    assert res.get("moved", 0) == 0 and "biblioteca" in res["message"], res
    assert not dest.exists() or _files(dest) == []


def test_settings_saves_hold_folder(server, tmp_path):
    from mlo import account
    from mlo.web import create_app
    account.create(tmp_path / "data", "dono", "D", "12345678")
    with TestClient(create_app(tmp_path / "data"), client=("192.168.0.10", 5000)) as c:
        c.post("/login", data={"user": "dono", "password": "12345678"})
        assert 'name="auto_hold"' in c.get("/settings").text
        bad = c.post("/settings", data={"auto_watch": str(server / "_MOVER"), "auto_dest": "", "auto_interval": "5",
                                        "auto_hold": str(tmp_path / "fora")})
        assert bad.status_code == 400
        ok = c.post("/settings", data={"auto_watch": str(server / "_MOVER"), "auto_dest": str(server / "Storage"),
                                       "auto_interval": "5", "auto_hold": str(server / "espera")},
                    follow_redirects=False)
        assert ok.status_code == 303
        assert settings.load(tmp_path / "data")["auto_hold"] == str(server / "espera")


from tests.test_v1201_discard import app  # noqa: E402,F401


def test_trash_cannot_contain_review_or_replaced(app):
    s = app.app.state.data_dir
    hold = app.tmp / "espera"
    settings.save(s, {"auto_dest": str(app.tmp / "Storage"), "auto_watch": str(app.tmp / "_MOVER"),
                      "auto_hold": str(hold)})
    for bad in (hold, hold / "_Revisar", hold / scanner.REPLACED_DIR, hold / "_Revisar" / "x"):
        assert app.post("/settings/folders", data={"trash_dir": str(bad)}).status_code == 400, bad
    assert app.post("/settings/folders", data={"trash_dir": str(hold / "_LIXEIRA")}).status_code == 200
