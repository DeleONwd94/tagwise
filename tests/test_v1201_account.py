"""Conta única do modo servidor: primeiro acesso, login, perfil e recuperação."""
import json
import os
import stat

import pytest
from fastapi.testclient import TestClient

from mlo import account, auth
from mlo.web import create_app

LAN = ("192.168.0.10", 50000)
WAN = ("8.8.8.8", 50000)


@pytest.fixture
def srv(monkeypatch, tmp_path):
    monkeypatch.setenv("TAGWISE_SERVER", "1")
    monkeypatch.setenv("TAGWISE_ROOTS", str(tmp_path))
    for k in ("TAGWISE_PASSWORD", "TAGWISE_HOSTS"):
        monkeypatch.delenv(k, raising=False)
    auth.FAILS.clear()
    auth.BLOCKED.clear()
    data = tmp_path / "data"

    def make(client=LAN):
        return TestClient(create_app(data), client=client)
    make.data = data
    return make


def _setup(c, user="dono", pw="senha-forte", name="Dono", **kw):
    return c.post("/setup", data={"name": name, "user": user, "password": pw, "repeat": pw}, **kw)


# ---------- módulo account ----------
def test_create_check(tmp_path):
    code = account.create(tmp_path, "Dono", "Fulano", "12345678")
    assert len(code.split("-")) == 4 and all(len(g) == 5 for g in code.split("-"))
    assert not set("0O1I") & set(code)
    assert account.check(tmp_path, "dono", "12345678")  # usuário sem diferenciar maiúsculas
    assert not account.check(tmp_path, "dono", "12345679")
    assert not account.check(tmp_path, "outro", "12345678")
    raw = (tmp_path / "account.json").read_text()
    assert "12345678" not in raw and code.replace("-", "") not in raw.upper()
    assert set(json.loads(raw)) == {"user", "name", "hash", "salt", "rhash", "rsalt", "gen"}
    if os.name != "nt":
        assert stat.S_IMODE((tmp_path / "account.json").stat().st_mode) == 0o600
    assert not list(tmp_path.glob("*.tmp"))
    with pytest.raises(FileExistsError):
        account.create(tmp_path, "x", "x", "12345678")


def test_short_password_refused(tmp_path):
    with pytest.raises(ValueError):
        account.create(tmp_path, "dono", "D", "1234567")
    assert not account.exists(tmp_path)


def test_recover_changes_password_and_code(tmp_path):
    code = account.create(tmp_path, "dono", "D", "12345678")
    with pytest.raises(ValueError):
        account.recover(tmp_path, "dono", "AAAAA-AAAAA-AAAAA-AAAAA", "novasenha1")
    new = account.recover(tmp_path, "dono", code.lower().replace("-", " "), "novasenha1")
    assert account.check(tmp_path, "dono", "novasenha1") and not account.check(tmp_path, "dono", "12345678")
    assert new != code
    with pytest.raises(ValueError):  # o código antigo morreu
        account.recover(tmp_path, "dono", code, "outrasenha1")


def test_change_password_profile_bump(tmp_path):
    account.create(tmp_path, "dono", "D", "12345678")
    k0 = account.session_key(tmp_path)
    with pytest.raises(ValueError):
        account.change_password(tmp_path, "errada!!", "novasenha1")
    account.change_password(tmp_path, "12345678", "novasenha1")
    k1 = account.session_key(tmp_path)
    assert k1 != k0 and account.check(tmp_path, "dono", "novasenha1")
    account.bump(tmp_path)
    assert account.session_key(tmp_path) != k1
    account.update_profile(tmp_path, "novo", "Nome Novo")
    assert account.load(tmp_path)["user"] == "novo" and account.check(tmp_path, "NOVO", "novasenha1")
    c1 = account.new_code(tmp_path)
    assert account.recover(tmp_path, "novo", c1, "terceira123")


def test_migrate_env(tmp_path):
    account.migrate_env(tmp_path, "s3nha")
    assert account.check(tmp_path, "admin", "s3nha")
    account.migrate_env(tmp_path, "outra")  # já existe: não mexe
    assert account.check(tmp_path, "admin", "s3nha")
    with pytest.raises(ValueError):  # sem código ainda: nada confere
        account.recover(tmp_path, "admin", "", "novasenha1")


# ---------- web ----------
def test_first_access_flow(srv):
    with srv() as c:
        r = c.get("/", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/setup"
        assert c.get("/setup").status_code == 200
        assert c.get("/static/app.css").status_code == 200
        r = c.post("/setup", data={"name": "D", "user": "dono", "password": "curta", "repeat": "curta"})
        assert r.status_code == 400 and not account.exists(srv.data)
        r = c.post("/setup", data={"name": "D", "user": "dono", "password": "senha-forte", "repeat": "diferente"})
        assert r.status_code == 400 and not account.exists(srv.data)
        r = _setup(c)
        assert r.status_code == 200 and "tw_session" in r.headers["set-cookie"]
        assert "download" in r.text and account.exists(srv.data)
        assert c.get("/").status_code == 200  # já entrou
        c.cookies.clear()
        assert c.get("/", follow_redirects=False).headers["location"].startswith("/login")
        assert c.get("/setup", follow_redirects=False).headers["location"] == "/login"
        assert _setup(c, user="invasor", follow_redirects=False).status_code == 303  # não recria
        assert account.load(srv.data)["user"] == "dono"


def test_setup_refused_outside_lan(srv):
    with srv(client=WAN) as c:
        assert c.get("/setup").status_code == 403
        assert _setup(c).status_code == 403 and not account.exists(srv.data)
        assert c.get("/", follow_redirects=False).status_code == 403
        assert c.get("/health").status_code == 200
    with srv() as c:  # via proxy reverso também não
        h = {"X-Forwarded-For": "8.8.8.8"}
        assert c.get("/setup", headers=h).status_code == 403
        assert c.post("/setup", headers=h, data={"name": "a", "user": "a", "password": "12345678",
                                                   "repeat": "12345678"}).status_code == 403
        assert not account.exists(srv.data)


def test_login_with_user_and_manifest_open(srv):
    account.create(srv.data, "dono", "D", "12345678")
    with srv() as c:
        assert c.get("/manifest.webmanifest").status_code in (200, 404)  # rota da tarefa 9; aberta pelo guard
        r = c.post("/login", data={"user": "dono", "password": "errada!!"})
        assert r.status_code == 401
        r = c.post("/login", data={"user": "outro", "password": "12345678"})
        assert r.status_code == 401
        r = c.post("/login", data={"user": "DONO", "password": "12345678"}, follow_redirects=False)
        assert r.status_code == 303 and c.get("/").status_code == 200
        assert 'name="user"' in srv().get("/login").text


def test_env_password_still_works_as_admin(srv, monkeypatch):
    monkeypatch.setenv("TAGWISE_PASSWORD", "s3nha")
    with srv(client=WAN) as c:  # com senha o proxy/internet pode
        assert c.get("/", follow_redirects=False).headers["location"].startswith("/login")
        assert c.post("/login", data={"user": "admin", "password": "errada"}).status_code == 401
        assert c.post("/login", data={"user": "root", "password": "s3nha"}).status_code == 401
        assert not account.exists(srv.data)
        r = c.post("/login", data={"user": "admin", "password": "s3nha"}, follow_redirects=False)
        assert r.status_code == 303 and c.get("/").status_code == 200
        assert account.check(srv.data, "admin", "s3nha")  # criou a conta
        monkeypatch.setenv("TAGWISE_PASSWORD", "mudou")  # a variável agora é ignorada
        assert c.get("/").status_code == 200
        c.cookies.clear()
        assert c.post("/login", data={"user": "admin", "password": "mudou"}).status_code == 401
        assert c.post("/login", data={"user": "admin", "password": "s3nha"}, follow_redirects=False).status_code == 303


def test_wrong_recovery_code_counts_in_lockout(srv):
    code = account.create(srv.data, "dono", "D", "12345678")
    with srv() as c:
        for _ in range(5):
            r = c.post("/recover", data={"user": "dono", "code": "AAAAA-AAAAA-AAAAA-AAAAA", "password": "novasenha1"})
            assert r.status_code in (401, 429)
        # bloqueado: nem o código certo nem o login servem
        r = c.post("/recover", data={"user": "dono", "code": code, "password": "novasenha1"})
        assert r.status_code == 429
        assert c.post("/login", data={"user": "dono", "password": "12345678"}).status_code == 429
    assert account.check(srv.data, "dono", "12345678")


def test_recover_flow(srv):
    code = account.create(srv.data, "dono", "D", "12345678")
    with srv() as c:
        assert c.get("/recover").status_code == 200
        r = c.post("/recover", data={"user": "dono", "code": code, "password": "novasenha1"})
        assert r.status_code == 200 and "tw_session" in r.headers["set-cookie"]
        assert account.check(srv.data, "dono", "novasenha1")
        assert c.get("/").status_code == 200
        r = c.post("/recover", data={"user": "dono", "code": code, "password": "outrasenha1"})
        assert r.status_code == 401  # código usado não vale mais


def test_change_password_invalidates_old_token(srv):
    account.create(srv.data, "dono", "D", "12345678")
    with srv() as a, srv() as b:
        for c in (a, b):
            c.post("/login", data={"user": "dono", "password": "12345678"})
            assert c.get("/").status_code == 200
        r = a.post("/profile/password", data={"current": "12345678", "new": "novasenha1", "repeat": "novasenha1"},
                   follow_redirects=False)
        assert r.status_code == 303
        assert a.get("/").status_code == 200  # este aparelho continua
        assert b.get("/", follow_redirects=False).status_code == 303  # o outro caiu
        r = a.post("/profile/password", data={"current": "errada!!", "new": "xxxxxxxx1", "repeat": "xxxxxxxx1"},
                   follow_redirects=False)
        assert r.status_code == 400
        assert account.check(srv.data, "dono", "novasenha1")


def test_profile_actions(srv):
    account.create(srv.data, "dono", "D", "12345678")
    with srv() as a, srv() as b:
        for c in (a, b):
            c.post("/login", data={"user": "dono", "password": "12345678"})
        r = a.post("/profile/name", data={"name": "Maria", "user": "maria", "current": "12345678"},
                   follow_redirects=False)
        assert r.status_code == 303 and account.load(srv.data)["user"] == "maria"
        assert b.get("/").status_code == 200  # nome/usuário não derruba sessão
        assert 'name="user"' in a.get("/settings").text and "Maria" in a.get("/settings").text
        r = a.post("/profile/code", data={"current": "errada!!"})
        assert r.status_code == 400
        r = a.post("/profile/code", data={"current": "12345678"})
        assert r.status_code == 200 and "download" in r.text
        r = a.post("/profile/logout-all", follow_redirects=False)
        assert r.status_code == 303
        assert b.get("/", follow_redirects=False).status_code == 303
        assert a.get("/").status_code == 200
    assert srv().post("/profile/name", data={"name": "x", "user": "x"}).status_code == 401


def test_desktop_has_no_account_routes(monkeypatch, tmp_path):
    monkeypatch.delenv("TAGWISE_SERVER", raising=False)
    with TestClient(create_app(tmp_path / "d"), client=WAN) as c:
        for p in ("/setup", "/recover", "/login"):
            assert c.get(p).status_code == 404
        assert "Perfil" not in c.get("/settings").text
        assert not (tmp_path / "d" / "account.json").exists()


# ---------- rodada de correções (revisão de segurança) ----------
def test_corrupt_account_fails_closed(srv):
    account.create(srv.data, "dono", "D", "12345678")
    f = srv.data / "account.json"
    good = f.read_bytes()
    for bad in (good[:20], b"", b"{}", b"\xff\xfe"):
        f.write_bytes(bad)
        assert account.exists(srv.data)  # o arquivo existe: nunca volta ao primeiro acesso
        with srv() as c:
            for path in ("/", "/setup", "/login", "/recover"):
                assert c.get(path, follow_redirects=False).status_code == 503
            assert _setup(c, user="invasor", follow_redirects=False).status_code == 503
            assert c.get("/static/app.css").status_code == 200 and c.get("/health").status_code == 200
        assert f.read_bytes() == bad  # nada foi sobrescrito
    with pytest.raises(FileExistsError):
        account.create(srv.data, "x", "x", "12345678")


def test_setup_cross_origin_post_refused(srv):
    with srv() as c:
        h = {"Host": "192.168.1.50:8767"}
        r = c.post("/setup", headers={**h, "Origin": "http://evil.example"},
                   data={"name": "a", "user": "a", "password": "12345678", "repeat": "12345678"})
        assert r.status_code == 403 and not account.exists(srv.data)
        r = c.post("/setup", headers={**h, "Referer": "http://evil.example/x"},
                   data={"name": "a", "user": "a", "password": "12345678", "repeat": "12345678"})
        assert r.status_code == 403 and not account.exists(srv.data)
        r = c.post("/setup", headers={**h, "Origin": "http://192.168.1.50:8767"},
                   data={"name": "a", "user": "a", "password": "12345678", "repeat": "12345678"})
        assert r.status_code == 200 and account.exists(srv.data)


def test_cross_origin_blocked_on_state_changing_posts(srv):
    account.create(srv.data, "dono", "D", "12345678")
    with srv() as c:
        c.post("/login", data={"user": "dono", "password": "12345678"})
        evil = {"Origin": "http://evil.example"}
        for path, data in (("/profile/logout-all", {}), ("/profile/code", {"current": "12345678"}),
                           ("/profile/password", {"current": "12345678", "new": "novasenha1", "repeat": "novasenha1"}),
                           ("/profile/name", {"name": "x", "user": "x", "current": "12345678"}),
                           ("/recover", {"user": "dono", "code": "x", "password": "novasenha1"}),
                           ("/settings", {"default_dest": ""})):
            assert c.post(path, headers=evil, data=data).status_code == 403, path
        assert account.check(srv.data, "dono", "12345678")
        # o próprio app (Origin = Host) continua passando, inclusive htmx
        ok = {"Origin": "http://testserver", "HX-Request": "true"}
        assert c.post("/profile/name", headers=ok, data={"name": "N", "user": "dono", "current": "12345678"},
                      follow_redirects=False).status_code == 303


def test_profile_name_needs_current_password(srv):
    account.create(srv.data, "dono", "D", "12345678")
    with srv() as c:
        c.post("/login", data={"user": "dono", "password": "12345678"})
        r = c.post("/profile/name", data={"name": "M", "user": "maria"})
        assert r.status_code == 400 and account.load(srv.data)["user"] == "dono"
        r = c.post("/profile/name", data={"name": "M", "user": "maria", "current": "errada!!"})
        assert r.status_code == 400 and account.load(srv.data)["user"] == "dono"
        for _ in range(4):  # errar a senha atual conta no mesmo bloqueio
            c.post("/profile/name", data={"name": "M", "user": "maria", "current": "errada!!"})
        r = c.post("/profile/name", data={"name": "M", "user": "maria", "current": "12345678"})
        assert r.status_code == 429 or r.status_code == 400
        assert account.load(srv.data)["user"] == "dono"
    auth.FAILS.clear()
    auth.BLOCKED.clear()
    with srv() as c:
        c.post("/login", data={"user": "dono", "password": "12345678"})
        r = c.post("/profile/name", data={"name": "M", "user": "maria", "current": "12345678"}, follow_redirects=False)
        assert r.status_code == 303 and account.load(srv.data)["user"] == "maria"


def test_profile_without_account_is_friendly(srv, monkeypatch):
    monkeypatch.setenv("TAGWISE_PASSWORD", "s3nha")
    with srv(client=WAN) as c:
        secret = auth.load_secret(srv.data)
        import time
        c.cookies.set("tw_session", auth.make_token(secret, int(time.time()) + 60))  # sessão antiga, sem conta
        assert c.get("/").status_code == 200
        for path, data in (("/profile/logout-all", {}), ("/profile/code", {"current": "s3nha"}),
                           ("/profile/password", {"current": "s3nha", "new": "novasenha1", "repeat": "novasenha1"}),
                           ("/profile/name", {"name": "x", "user": "x", "current": "s3nha"})):
            r = c.post(path, data=data)
            assert r.status_code == 400 and "admin" in r.text, path


def test_code_page_not_cached(srv):
    with srv() as c:
        r = _setup(c)
        assert r.headers["cache-control"] == "no-store"
    code = account.create(srv.data.parent / "d2", "dono", "D", "12345678")
    assert code


def test_x_real_ip_counts_as_proxy(srv):
    with srv() as c:
        assert c.get("/setup", headers={"X-Real-IP": "8.8.8.8"}).status_code == 403


def test_open_paths_match_exactly(srv):
    account.create(srv.data, "dono", "D", "12345678")
    with srv() as c:
        for p in ("/setupX", "/loginx", "/recover/x", "/sw.jsx", "/manifest.webmanifestx", "/healthz"):
            assert c.get(p, follow_redirects=False).status_code in (303, 401), p
        assert c.get("/sw.js").status_code in (200, 404)


def test_login_hint_for_env_password_without_account(srv, monkeypatch):
    monkeypatch.setenv("TAGWISE_PASSWORD", "s3nha")
    with srv(client=WAN) as c:
        assert "Use o usuário admin e a senha de antes." in c.get("/login").text
    monkeypatch.delenv("TAGWISE_PASSWORD")
    account.create(srv.data, "dono", "D", "12345678")
    with srv() as c:
        assert "senha de antes" not in c.get("/login").text


def test_profile_wrong_current_when_blocked_shows_lockout(srv):
    account.create(srv.data, "dono", "D", "12345678")
    with srv() as c:
        c.post("/login", data={"user": "dono", "password": "12345678"})
        data = {"current": "errada!!", "new": "xxxxxxxx1", "repeat": "xxxxxxxx1"}
        for _ in range(auth.MAX_FAILS - 1):
            assert "Senha atual errada" in c.post("/profile/password", data=data).text
        r = c.post("/profile/password", data=data)
        assert "Muitas tentativas" in r.text and "Senha atual errada" not in r.text
