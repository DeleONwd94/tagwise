"""Modo servidor (NAS): senha, pastas permitidas, rede local e Host."""
import pytest
from fastapi.testclient import TestClient

from mlo import __version__, account, auth, config
from mlo.web import create_app

LAN = ("192.168.0.10", 50000)
WAN = ("8.8.8.8", 50000)


@pytest.fixture
def music(tmp_path):
    m = tmp_path / "music"
    (m / "Rock").mkdir(parents=True)
    (m / "Pop").mkdir()
    return m


@pytest.fixture
def server(monkeypatch, tmp_path, music):
    monkeypatch.setenv("TAGWISE_SERVER", "1")
    monkeypatch.setenv("TAGWISE_ROOTS", str(music))
    monkeypatch.delenv("TAGWISE_PASSWORD", raising=False)
    monkeypatch.delenv("TAGWISE_HOSTS", raising=False)
    auth.FAILS.clear()
    auth.BLOCKED.clear()

    def make(password=None, client=LAN, acct=True):
        """Sem senha: por padrão já existe uma conta e o cliente entrou (acct=False = primeiro acesso)."""
        if password:
            monkeypatch.setenv("TAGWISE_PASSWORD", password)
        elif acct:
            account.create(tmp_path / "data", "dono", "Dono", "12345678")
        c = TestClient(create_app(tmp_path / "data"), client=client)
        if acct and not password:
            c.post("/login", data={"user": "dono", "password": "12345678"}, follow_redirects=False)
        return c
    return make


def _login(c, pw="s3nha", nxt="/"):
    return c.post("/login", data={"user": "admin", "password": pw, "next": nxt}, follow_redirects=False)


def test_config_helpers(monkeypatch, tmp_path, music):
    monkeypatch.delenv("TAGWISE_SERVER", raising=False)
    assert not config.server() and config.allowed(tmp_path)
    monkeypatch.setenv("TAGWISE_SERVER", "1")
    monkeypatch.setenv("TAGWISE_ROOTS", f"{music}{config.ROOTS_SEP}{tmp_path / 'outra'}")
    assert config.server() and config.roots()[0] == music
    assert config.allowed(music / "Rock") and config.allowed(music)
    assert not config.allowed(tmp_path / "x")
    assert not config.allowed(music / ".." / "x")  # ".." não escapa
    monkeypatch.delenv("MLO_DATA_DIR", raising=False)
    monkeypatch.setenv("TAGWISE_DATA", str(tmp_path / "d"))
    assert config.data_dir() == tmp_path / "d"


def test_login_required(server):
    with server("s3nha") as c:
        r = c.get("/review?job=1", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login?next=/review%3Fjob%3D1"
        assert c.post("/scan", data={"roots": "x"}).status_code == 401
        assert c.get("/api/dirs").status_code == 401
        assert c.get("/", headers={"HX-Request": "true"}).status_code == 401
        assert c.get("/static/app.css").status_code == 200
        r = c.get("/login")
        assert r.status_code == 200 and 'name="password"' in r.text


def test_login_sets_cookie(server):
    with server("s3nha") as c:
        r = _login(c, nxt="/settings")
        assert r.status_code == 303 and r.headers["location"] == "/settings"
        sc = r.headers["set-cookie"]
        assert "tw_session=" in sc and "HttpOnly" in sc and "samesite=lax" in sc.lower()
        assert "Max-Age=2592000" in sc and "Secure" not in sc
        assert c.get("/").status_code == 200
        # cookie adulterado não vale
        tok = c.cookies["tw_session"]
        c.cookies.set("tw_session", tok[:-1] + ("1" if tok[-1] == "0" else "0"))
        assert c.get("/", follow_redirects=False).status_code == 303
        # https atrás do proxy → Secure
        r = c.post("/login", data={"user": "admin", "password": "s3nha"}, headers={"x-forwarded-proto": "https"},
                   follow_redirects=False)
        assert "Secure" in r.headers["set-cookie"]
        r = c.get("/logout", follow_redirects=False)
        assert r.status_code == 303
        assert c.get("/", follow_redirects=False).status_code == 303


def test_login_next_only_relative(server):
    with server("s3nha") as c:
        assert _login(c, nxt="//evil.com").headers["location"] == "/"
        assert _login(c, nxt="https://evil.com").headers["location"] == "/"


def test_cookie_expired(server, tmp_path):
    with server("s3nha") as c:
        secret = auth.load_secret(tmp_path / "data")
        assert (tmp_path / "data" / "secret").read_bytes() == secret and len(secret) == 32
        c.cookies.set("tw_session", auth.make_token(secret, 1000))  # expirou em 1970
        assert c.get("/", follow_redirects=False).status_code == 303
        import time
        c.cookies.set("tw_session", auth.make_token(secret, int(time.time()) + 60))
        assert c.get("/").status_code == 200


def test_wrong_password(server):
    with server("s3nha") as c:
        r = _login(c, pw="errada")
        assert r.status_code == 401 and "tw_session" not in r.headers.get("set-cookie", "")
        for _ in range(4):
            _login(c, pw="errada")
        r = _login(c)  # certa, mas bloqueada por 5 minutos
        assert r.status_code == 429


def test_no_password_lan_only(server):
    """Sem conta e sem senha (primeiro acesso): só a rede local; tudo leva a /setup."""
    with server(acct=False) as c:
        r = c.get("/", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/setup"
        assert c.get("/login", follow_redirects=False).status_code == 303
    with server(client=WAN, acct=False) as c:
        assert c.get("/").status_code == 403
        assert c.get("/health").status_code == 200


def test_hosts(server, monkeypatch):
    monkeypatch.setenv("TAGWISE_HOSTS", "tagwise.example.com,192.168.1.50:8765")
    with server() as c:
        assert c.get("/", headers={"host": "evil.com"}).status_code == 400
        assert c.get("/", headers={"host": "tagwise.example.com"}).status_code == 200
        assert c.get("/", headers={"host": "tagwise.example.com:443"}).status_code == 200
        assert c.get("/", headers={"host": "192.168.1.50:8765"}).status_code == 200
        assert c.get("/health", headers={"host": "127.0.0.1:8765"}).status_code == 200


def test_server_rejects_outside_roots(server, tmp_path, music):
    out = tmp_path / "fora"
    out.mkdir()
    with server() as c:
        r = c.post("/scan", data={"roots": f"{music / 'Rock'}\n{out}"})
        assert r.status_code == 400 and c.app.state.runner.list_jobs() == []
        r = c.post("/scan", data={"roots": str(music / "Rock" / ".." / ".." / "fora")})
        assert r.status_code == 400
        r = c.post("/organize", data={"job": 1, "dest": str(out), "pattern": "artist_album"})
        assert r.status_code == 400
        r = c.post("/settings", data={"default_dest": str(out)})
        assert r.status_code == 400
        assert c.post("/settings", data={"default_dest": str(music / "Org")}, follow_redirects=False).status_code == 303
        assert c.post("/api/pick-folder").status_code == 404
        assert c.post("/api/open", data={"path": str(music)}).status_code == 404
        assert c.get("/api/update").status_code == 404
        assert c.post("/api/update/install").status_code == 404


def test_dirs_lists_roots(server, tmp_path, music):
    with server() as c:
        d = c.get("/api/dirs").json()
        assert [x["path"] for x in d["dirs"]] == [str(music)] and d["shortcuts"] == []
        d = c.get("/api/dirs", params={"path": str(music)}).json()
        assert [x["name"] for x in d["dirs"]] == ["Pop", "Rock"] and d["parent"] == ""
        d = c.get("/api/dirs", params={"path": str(music / "Rock")}).json()
        assert d["parent"] == str(music)
        assert c.get("/api/dirs", params={"path": str(tmp_path)}).status_code == 403
        assert c.get("/api/dirs", params={"path": str(music / "..")}).status_code == 403
        r = c.get("/")
        assert "window.TAGWISE_SERVER = true" in r.text


def test_health(server, tmp_path, monkeypatch):
    with server("s3nha") as c:
        assert c.get("/health").json() == {"ok": True, "version": __version__}
    monkeypatch.delenv("TAGWISE_SERVER")
    with TestClient(create_app(tmp_path / "d2")) as c:
        assert c.get("/health").json() == {"ok": True, "version": __version__}


def test_desktop_mode_unchanged(monkeypatch, tmp_path):
    for k in ("TAGWISE_SERVER", "TAGWISE_ROOTS", "TAGWISE_PASSWORD", "TAGWISE_HOSTS"):
        monkeypatch.delenv(k, raising=False)
    with TestClient(create_app(tmp_path / "data"), client=WAN) as c:
        r = c.get("/", follow_redirects=False)
        assert r.status_code == 200 and "window.TAGWISE_SERVER = false" in r.text
        d = c.get("/api/dirs").json()
        assert d["dirs"] and "shortcuts" in d
        assert c.get("/api/dirs", params={"path": str(tmp_path)}).status_code == 200
        assert c.get("/login").status_code == 404
        assert not (tmp_path / "data" / "secret").exists()


def test_bad_cookie_not_500(server):
    with server("s3nha") as c:
        c.cookies.clear()
        for bad in ("1.é", "é.é", "9999999999.ção", "x", ""):
            h = {"cookie": f"tw_session={bad}".encode("utf-8")}  # bytes crus: como chegaria de um cliente qualquer
            assert c.get("/", headers=h, follow_redirects=False).status_code == 303
            assert c.post("/scan", data={"roots": "x"}, headers=h).status_code == 401


def test_no_password_refuses_proxied(server, capsys):
    with server(acct=False) as c:
        assert "sem conta" in capsys.readouterr().err
        assert c.get("/", follow_redirects=False).status_code == 303
        assert c.get("/", headers={"X-Forwarded-For": "8.8.8.8"}).status_code == 403
        assert c.get("/", headers={"Forwarded": "for=8.8.8.8"}).status_code == 403
        assert c.get("/health", headers={"X-Forwarded-For": "8.8.8.8"}).status_code == 200
    with server("s3nha") as c:
        assert "sem conta" not in capsys.readouterr().err
        _login(c)
        assert c.get("/", headers={"X-Forwarded-For": "8.8.8.8"}).status_code == 200  # com senha o proxy pode


def test_password_change_logs_out(server, monkeypatch):
    with server("s3nha") as c:
        secret = auth.load_secret(c.app.state.data_dir)
        import time
        tok = auth.make_token(secret, int(time.time()) + 60)  # sessão antiga, ainda sem conta
        c.cookies.set("tw_session", tok)
        assert c.get("/").status_code == 200
        monkeypatch.setenv("TAGWISE_PASSWORD", "outra")  # sem conta ainda: trocar a variável derruba
        assert c.get("/", follow_redirects=False).status_code == 303


def test_secret_file_reused_and_private(tmp_path):
    d = tmp_path / "data"
    a = auth.load_secret(d)
    assert auth.load_secret(d) == a and len(a) == 32
    import os
    import stat
    if os.name != "nt":
        assert stat.S_IMODE((d / "secret").stat().st_mode) == 0o600
    (d / "secret").write_bytes(b"curto")  # estragado: gera outro
    b = auth.load_secret(d)
    assert len(b) == 32 and (d / "secret").read_bytes() == b


def test_global_fail_limit_not_tied_to_ip(server, monkeypatch):
    """Muitas senhas erradas no total (de IPs diferentes) → ninguém entra por 5 minutos."""
    now = 1000.0
    for i in range(auth.GLOBAL_MAX_FAILS):
        assert not auth._blocked(f"10.0.{i}.1", now)
        auth._failed(f"10.0.{i}.1", now)
    assert auth._blocked("10.9.9.9", now + 1)  # IP novo, mas o limite geral estourou
    assert not auth._blocked("10.9.9.9", now + auth.WINDOW + 1)
    with server("s3nha") as c:
        monkeypatch.setattr(auth.time, "time", lambda: now + 2)
        r = _login(c)  # senha certa, mas bloqueio geral
        assert r.status_code == 429


def test_fail_tables_pruned_and_capped(server):
    now = 1000.0
    for i in range(3):
        auth._failed(f"10.1.0.{i}", now)
    auth.BLOCKED["10.2.0.1"] = now + 10
    auth._failed("10.3.0.1", now + auth.WINDOW + 20)  # tudo antigo já venceu
    assert set(auth.FAILS) <= {"10.3.0.1", auth.ALL}
    assert "10.2.0.1" not in auth.BLOCKED
    for i in range(auth.MAX_IPS + 50):
        auth.FAILS[f"11.0.{i // 250}.{i % 250}"] = [now + auth.WINDOW + 20]
    auth._failed("10.3.0.2", now + auth.WINDOW + 21)
    assert len(auth.FAILS) <= auth.MAX_IPS + 1  # + a conta geral
