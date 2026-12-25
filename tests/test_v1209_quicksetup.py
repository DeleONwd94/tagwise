"""Configuração rápida (1.2.0.9): uma pasta só e o resto criado e configurado."""
import pytest
from fastapi.testclient import TestClient

from mlo import i18n, quicksetup, scanner, settings
from mlo.web import create_app
from tests.conftest import make_wav


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    monkeypatch.delenv("TAGWISE_SERVER", raising=False)
    with TestClient(create_app(tmp_path / "data"), base_url="http://127.0.0.1") as c:
        yield c


@pytest.fixture
def server(tmp_path, monkeypatch):
    music = tmp_path / "music"
    music.mkdir()
    monkeypatch.setenv("TAGWISE_SERVER", "1")
    monkeypatch.setenv("TAGWISE_ROOTS", str(music))
    from mlo import auto
    monkeypatch.setattr(auto.AutoOrganizer, "start", lambda self: None)
    return music


def test_suggest_and_plan_server(server):
    assert quicksetup.suggest() == {"base": str(server), "library": "", "inbox": ""}
    f = quicksetup.plan(str(server))
    assert {k: p.name for k, p in f.items()} == {"base": "music", "library": "Biblioteca", "inbox": "Entrada",
                                                "review": "_Revisar", "discard": "_Descarte", "trash": "_LIXEIRA"}
    quicksetup.create(f)
    assert all(p.is_dir() for p in f.values()) and not list(server.glob(".tagwise-*"))
    v = quicksetup.values(f, True)
    assert set(v) <= set(settings.DEFAULTS) and v["auto_enabled"] and v["auto_hold"] == str(server)


def test_two_mounts_are_used_as_they_are(tmp_path, monkeypatch):
    import os
    lib, inbox = tmp_path / "library", tmp_path / "inbox"
    lib.mkdir(), inbox.mkdir()
    monkeypatch.setenv("TAGWISE_SERVER", "1")
    monkeypatch.setenv("TAGWISE_ROOTS", os.pathsep.join([str(lib), str(inbox)]))
    s = quicksetup.suggest()
    f = quicksetup.plan(**s)
    assert f["library"] == lib and f["inbox"] == inbox and f["trash"].parent == inbox


@pytest.mark.parametrize("base,library,inbox", [
    ("", "", ""), ("{m}/x", "{m}", ""), ("{m}", "{m}", ""), ("{m}", "{m}/a", "{m}/a"),
    ("{m}", "{m}/a", "{m}/a/b"), ("{m}/..", "", ""), ("musicas", "", "")])
def test_bad_folders_are_refused(server, base, library, inbox):
    with pytest.raises(quicksetup.SetupError):
        quicksetup.plan(*(x.format(m=server) for x in (base, library, inbox)))


def test_names_follow_language_and_keep_existing(tmp_path):
    i18n.set_lang("en")
    assert scanner.special_name("review", tmp_path) == "_Review"
    (tmp_path / "_Revisar").mkdir()
    assert scanner.special_name("review", tmp_path) == "_Revisar"  # quem já usava continua na mesma
    for n in ("_Review", "_Replaced", "_Trash", "_Discarded", "_Duplicates", "_Papelera"):
        make_wav(tmp_path / n / "a.wav")
    make_wav(tmp_path / "ok" / "a.wav")
    assert [p.parent.name for p in scanner.iter_audio_files([tmp_path])] == ["ok"]


def test_first_run_card_creates_and_configures(desktop, tmp_path):
    assert 'id="quick-setup"' in desktop.get("/").text
    base = tmp_path / "Minhas"
    r = desktop.post("/quick-setup", data={"base": str(base)})
    assert r.status_code == 200 and "Tudo pronto" in r.text and 'id="quick-setup"' not in r.text
    s = settings.load(tmp_path / "data")
    assert s["default_dest"] == str(base / "Biblioteca") and s["discard_dir"] == str(base / "_Descarte")
    assert (base / "Biblioteca").is_dir() and not s["auto_watch"]
    assert 'id="quick-setup"' in desktop.get("/?setup=1").text


def test_skip_and_error(desktop, tmp_path):
    r = desktop.post("/quick-setup", data={"base": "relativa"})
    assert r.status_code == 400 and "caminho completo" in r.text and 'value="relativa"' in r.text
    assert not settings.load(tmp_path / "data")["setup_done"]
    assert 'id="quick-setup"' not in desktop.post("/quick-setup", data={"skip": "1"}).text


def test_old_users_never_see_the_card():
    s = dict(settings.DEFAULTS)
    assert quicksetup.pending(s, False) and not quicksetup.pending(s, True)
    assert not quicksetup.pending({**s, "default_dest": "/x"}, False)
    assert not quicksetup.pending({**s, "auto_watch": "/x"}, False)


def test_library_inside_scanned_folder(desktop, tmp_path):
    """Coleção na própria pasta principal: copia para a Biblioteca dentro dela, que fica fora das análises."""
    base = tmp_path / "Musica"
    make_wav(base / "solta.wav", tags={"title": "T", "artist": "A", "album": "B"})
    desktop.post("/quick-setup", data={"base": str(base)})
    make_wav(base / "Biblioteca" / "A" / "pronta.wav")
    run = desktop.app.state.runner
    job = run.start_scan([base])
    run.wait(job, 30)
    assert run.get(job)["total"] == 1
    dest = str(base / "Biblioteca")
    t = desktop.get("/organize", params={"job": job, "dest": dest, "pattern": "artist_album", "mode": "copy",
                                         "preview": "1"}).text
    assert "não pode ficar dentro da pasta de origem" not in t
    other = desktop.get("/organize", params={"job": job, "dest": str(base / "Outra"), "pattern": "artist_album",
                                             "mode": "copy", "preview": "1"}).text
    assert "não pode ficar dentro da pasta de origem" in other
    job = run.start_scan([base / "Biblioteca"])
    run.wait(job, 30)
    assert run.get(job)["total"] == 1
