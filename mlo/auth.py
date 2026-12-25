"""Modo servidor: login por senha, só rede local sem senha e conferência do Host.

Só é instalado quando TAGWISE_SERVER=1; no app do Windows nada disto roda.
"""
import hashlib
import hmac
import ipaddress
import os
import secrets
import sys
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response

from mlo import account, config
from mlo.i18n import tr

COOKIE = "tw_session"
MAX_AGE = 30 * 24 * 3600  # 30 dias
OPEN_PREFIX = ("/static/",)
OPEN_EXACT = ("/login", "/health", "/setup", "/recover", "/manifest.webmanifest", "/sw.js")


def is_open(path: str) -> bool:
    """Páginas sem login: só os caminhos exatos (/setupX não passa) e a pasta /static/."""
    return path in OPEN_EXACT or path.startswith(OPEN_PREFIX)


def same_origin(headers) -> bool:
    """Pedido que muda coisas só vale se vier da própria página: Origin (ou Referer) com o mesmo Host.
    Sem nenhum dos dois não é navegador (curl, testes): passa; navegador sempre manda Origin em POST."""
    from urllib.parse import urlsplit
    hosts = {h.strip().lower() for h in (headers.get("host", ""), headers.get("x-forwarded-host", "")) if h.strip()}
    for h in ("origin", "referer"):
        v = headers.get(h)
        if v:
            return urlsplit(v).netloc.lower() in hosts
    return True
LAN = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                          "::1/128", "fc00::/7", "fe80::/10")]
MAX_FAILS, WINDOW = 5, 300  # 5 senhas erradas em 5 minutos → 5 minutos bloqueado
GLOBAL_MAX_FAILS = 20  # 20 erradas em 5 minutos somando todos os IPs → ninguém entra por 5 minutos
MAX_IPS = 1000  # teto das tabelas: IPs falsos não fazem a memória crescer sem fim
ALL = "*"  # chave da conta geral (não é IP)
FAILS: dict[str, list[float]] = {}  # ip -> horários das tentativas erradas
BLOCKED: dict[str, float] = {}  # ip -> até quando está bloqueado


def load_secret(data_dir: Path) -> bytes:
    """Chave das sessões: 32 bytes aleatórios em data_dir/secret, criada uma vez só."""
    f = Path(data_dir) / "secret"
    if f.is_file() and len(data := f.read_bytes()) == 32:
        return data
    f.parent.mkdir(parents=True, exist_ok=True)
    if f.exists():  # arquivo estragado (tamanho errado): troca por um novo
        f.unlink()
    data = secrets.token_bytes(32)
    try:
        # criado já com permissão só do dono, sem instante em que outro usuário possa ler
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError:  # outro processo criou agora: usa o dele
        return f.read_bytes()
    with os.fdopen(fd, "wb") as out:
        out.write(data)
    return data


def _sign(secret: bytes, expiry: int, extra: bytes | None = None) -> str:
    # a senha entra na chave: trocá-la (ou "sair de todos") derruba as sessões abertas.
    # extra = hash+gen da conta; sem conta, vale o TAGWISE_PASSWORD como sempre
    key = secret + (extra if extra is not None else hashlib.sha256(config.password().encode()).digest())
    return hmac.new(key, str(expiry).encode(), hashlib.sha256).hexdigest()


def make_token(secret: bytes, expiry: int, extra: bytes | None = None) -> str:
    return f"{expiry}.{_sign(secret, expiry, extra)}"


def valid_token(secret: bytes, token: str | None, extra: bytes | None = None) -> bool:
    try:
        exp, sig = (token or "").split(".", 1)
        expiry = int(exp)
    except ValueError:
        return False
    # em bytes: compare_digest com texto não-ASCII daria erro (e um 500)
    return hmac.compare_digest(sig.encode(), _sign(secret, expiry, extra).encode()) and expiry > time.time()


def is_lan(host: str | None) -> bool:
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in n for n in LAN)


def host_ok(host: str, allowed: list[str]) -> bool:
    """Compara o Host com e sem a porta (a lista pode ter 'nome' ou 'nome:porta')."""
    host = host.strip().lower()
    if host.startswith("["):  # IPv6: [::1]:8765
        bare = host.split("]")[0] + "]"
    else:
        bare = host.rsplit(":", 1)[0]
    return host in allowed or bare in allowed


def safe_next(nxt: str | None) -> str:
    """Só volta para endereços do próprio app ("/algo"), nunca para outro site."""
    nxt = nxt or "/"
    return nxt if nxt.startswith("/") and not nxt.startswith("//") and "\\" not in nxt else "/"


def _blocked(ip: str, now: float) -> bool:
    if BLOCKED.get(ALL, 0) > now or BLOCKED.get(ip, 0) > now:
        return True
    BLOCKED.pop(ip, None)
    return False


def _prune(now: float) -> None:
    """Tira o que já venceu e, se ainda passar do teto, os IPs mais antigos."""
    for ip in [k for k, v in BLOCKED.items() if v <= now]:
        del BLOCKED[ip]
    for ip in [k for k, v in FAILS.items() if not v or now - v[-1] >= WINDOW]:
        del FAILS[ip]
    for table, last in ((FAILS, lambda k: FAILS[k][-1]), (BLOCKED, lambda k: BLOCKED[k])):
        ips = [k for k in table if k != ALL]
        if len(ips) > MAX_IPS:
            for ip in sorted(ips, key=last)[:len(ips) - MAX_IPS]:
                del table[ip]


def _count(key: str, limit: int, now: float) -> None:
    recent = [t for t in FAILS.get(key, []) if now - t < WINDOW] + [now]
    FAILS[key] = recent
    if len(recent) >= limit:
        BLOCKED[key] = now + WINDOW
        FAILS.pop(key, None)


def _failed(ip: str, now: float) -> None:
    _count(ip, MAX_FAILS, now)
    _count(ALL, GLOBAL_MAX_FAILS, now)  # conta geral: trocar de IP não escapa do limite
    _prune(now)


def _secure(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"


def _is_local(request: Request) -> bool:
    # veio por um proxy reverso: o IP visto é o do proxy, o de verdade pode ser da internet
    proxied = any(h in request.headers for h in ("x-forwarded-for", "forwarded", "x-real-ip"))
    return not proxied and is_lan(request.client.host if request.client else None)


def install(app: FastAPI, data_dir: Path) -> None:
    """Liga a proteção do modo servidor no app."""
    data_dir = Path(data_dir)
    secret = load_secret(data_dir)
    if not config.password() and not account.exists(data_dir):
        print("\n" + "!" * 72 + "\nTAGWISE: modo servidor sem conta. Abra o Tagwise na rede local para criar o acesso\n"
              "(primeiro acesso). Não publique na internet antes de criar a conta.\n" + "!" * 72 + "\n",
              file=sys.stderr, flush=True)

    def extra() -> bytes | None:
        return account.session_key(data_dir)  # None sem conta → vale TAGWISE_PASSWORD

    def page(request: Request, name: str, ctx: dict, status: int = 200):
        from mlo.web import templates  # aqui para não importar em círculo
        return templates.TemplateResponse(request, name, ctx, status_code=status)

    def login_page(request: Request, nxt: str, error: str = "", status: int = 200):
        return page(request, "login.html", {"next": safe_next(nxt), "error": error,
                                            "can_recover": account.exists(data_dir),
                                            "legacy_hint": bool(config.password()) and not account.exists(data_dir)}, status)

    def with_session(resp: Response, request: Request, now: float) -> Response:
        resp.set_cookie(COOKIE, make_token(secret, int(now) + MAX_AGE, extra()), max_age=MAX_AGE, path="/",
                        httponly=True, samesite="lax", secure=_secure(request))
        return resp

    def code_page(request: Request, code: str, title: str, note: str = "", next_url: str = "/", status: int = 200):
        dl = "data:text/plain;charset=utf-8," + quote(f"Tagwise - codigo de recuperacao\n{code}\n")
        resp = page(request, "setup.html", {"mode": "code", "code": code, "title": title, "note": note,
                                            "next_url": next_url, "dl": dl}, status)
        resp.headers["Cache-Control"] = "no-store"  # o código aparece só uma vez: nada de cache/histórico
        return resp

    def msg_page(request: Request, error: str, status: int = 400):
        return page(request, "setup.html", {"mode": "msg", "error": error, "title": tr("Perfil")}, status)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if path == "/health":
            return await call_next(request)
        hosts = [h.strip().lower() for h in os.environ.get("TAGWISE_HOSTS", "").split(",") if h.strip()]
        if hosts and not host_ok(request.headers.get("host", ""), hosts):
            return PlainTextResponse(tr("Host não permitido"), 400)
        if request.method not in ("GET", "HEAD", "OPTIONS") and path != "/login" and not same_origin(request.headers):
            return PlainTextResponse(tr("Pedido de outro site recusado"), 403)
        if account.unreadable(data_dir):  # arquivo da conta estragado: fecha tudo, nunca recria a conta
            if path.startswith("/static/"):
                return await call_next(request)
            return PlainTextResponse(tr("Conta ilegível — veja a pasta de dados"), 503)
        if not config.password() and not account.exists(data_dir):  # primeiro acesso: só a rede de casa
            if path.startswith("/static/") or path in ("/manifest.webmanifest", "/sw.js"):
                return await call_next(request)
            if not _is_local(request):
                return PlainTextResponse(tr("Acesso permitido só na rede local"), 403)
            if path == "/setup":
                return await call_next(request)
            if request.method == "GET" and not request.headers.get("hx-request") and not path.startswith("/api/"):
                return RedirectResponse("/setup", status_code=303)
            return JSONResponse({"error": tr("Crie o acesso primeiro")}, 401, headers={"HX-Redirect": "/setup"})
        if is_open(path) or valid_token(secret, request.cookies.get(COOKIE), extra()):
            return await call_next(request)
        page_req = request.method == "GET" and not request.headers.get("hx-request") and not path.startswith("/api/")
        if page_req:
            nxt = path + ("?" + request.url.query if request.url.query else "")
            return RedirectResponse("/login?next=" + quote(nxt, safe="/"), status_code=303)
        # HTMX não troca a tela num 401: o cabeçalho manda a página ir para o login
        return JSONResponse({"error": tr("Entre com a senha")}, 401, headers={"HX-Redirect": "/login"})

    # ---------- primeiro acesso ----------
    def setup_open() -> bool:
        return not config.password() and not account.exists(data_dir)

    @app.get("/setup")
    def setup_form(request: Request):
        if not setup_open():
            return RedirectResponse("/login", status_code=303)
        if not _is_local(request):
            return PlainTextResponse(tr("Acesso permitido só na rede local"), 403)
        return page(request, "setup.html", {"mode": "form", "title": tr("Criar acesso"), "error": "", "v": {}})

    @app.post("/setup")
    def setup(request: Request, name: str = Form(""), user: str = Form(""), password: str = Form(""),
              repeat: str = Form("")):
        if not setup_open():
            return RedirectResponse("/login", status_code=303)
        if not _is_local(request):
            return PlainTextResponse(tr("Acesso permitido só na rede local"), 403)

        def again(msg: str):
            return page(request, "setup.html", {"mode": "form", "title": tr("Criar acesso"), "error": msg,
                                                "v": {"name": name, "user": user}}, 400)
        if password != repeat:
            return again(tr("As senhas não são iguais"))
        try:
            code = account.create(data_dir, user, name, password)
        except FileExistsError:
            return RedirectResponse("/login", status_code=303)
        except ValueError as e:
            return again(tr(str(e)))
        return with_session(code_page(request, code, tr("Acesso criado"), tr("Você já está dentro.")), request, time.time())

    # ---------- login / recuperação ----------
    @app.get("/login")
    def login_form(request: Request, next: str = "/"):
        if setup_open():
            return RedirectResponse("/setup", status_code=303)
        return login_page(request, next)

    @app.post("/login")
    def login(request: Request, user: str = Form(""), password: str = Form(""), next: str = Form("/")):
        if setup_open():
            return RedirectResponse("/setup", status_code=303)
        ip, now = request.client.host if request.client else "?", time.time()
        if _blocked(ip, now):
            return login_page(request, next, tr("Muitas tentativas erradas. Espere 5 minutos."), 429)
        if account.exists(data_dir):
            ok = account.check(data_dir, user, password)
        else:  # quem usa TAGWISE_PASSWORD: admin + essa senha, e a conta nasce com ela
            env = config.password()
            ok = (hmac.compare_digest(user.strip().casefold().encode(), b"admin")
                  & hmac.compare_digest(password.encode(), env.encode()))
            if ok:
                account.migrate_env(data_dir, env)
        if not ok:
            _failed(ip, now)
            return login_page(request, next, tr("Usuário ou senha errados"), 401)
        FAILS.pop(ip, None)
        return with_session(RedirectResponse(safe_next(next), status_code=303), request, now)

    @app.get("/recover")
    def recover_form(request: Request):
        if not account.exists(data_dir):
            return RedirectResponse("/login", status_code=303)
        return page(request, "recover.html", {"error": ""})

    @app.post("/recover")
    def recover(request: Request, user: str = Form(""), code: str = Form(""), password: str = Form("")):
        if not account.exists(data_dir):
            return RedirectResponse("/login", status_code=303)
        ip, now = request.client.host if request.client else "?", time.time()
        if _blocked(ip, now):
            return page(request, "recover.html", {"error": tr("Muitas tentativas erradas. Espere 5 minutos.")}, 429)
        if len(password) < account.MIN_PASSWORD:
            return page(request, "recover.html", {"error": tr("A senha nova precisa ter pelo menos 8 caracteres")}, 400)
        try:
            new = account.recover(data_dir, user, code, password)
        except ValueError:
            _failed(ip, now)  # código errado conta no mesmo bloqueio do login
            return page(request, "recover.html", {"error": tr("Usuário ou código errado")}, 401)
        FAILS.pop(ip, None)
        return with_session(code_page(request, new, tr("Senha trocada"),
                                      tr("Este é o seu novo código de recuperação. O antigo não vale mais.")),
                            request, now)

    @app.api_route("/logout", methods=["GET", "POST"])
    def logout():
        resp: Response = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(COOKIE, path="/")
        return resp

    # ---------- perfil (Configurações) ----------
    def confirm_current(request: Request, current: str) -> bool:
        """Confere a senha atual; errar aqui conta no mesmo bloqueio do login."""
        ip, now = request.client.host if request.client else "?", time.time()
        if _blocked(ip, now):
            return False
        acc = account.load(data_dir)
        if acc and account.check(data_dir, acc["user"], current):
            return True
        _failed(ip, now)
        return False

    def wrong_current(request: Request):
        """Senha atual não confere: se o IP está bloqueado, diz isso em vez de "senha errada"."""
        ip = request.client.host if request.client else "?"
        return msg_page(request, tr("Muitas tentativas erradas. Espere 5 minutos.") if _blocked(ip, time.time())
                        else tr("Senha atual errada"))

    def back(request: Request, ok: str) -> Response:
        return with_session(RedirectResponse(f"/settings?pok={ok}#perfil", status_code=303), request, time.time())

    def no_account(request: Request):
        """Sessão antiga do TAGWISE_PASSWORD, ainda sem conta: o Perfil não tem o que mudar."""
        if account.load(data_dir) is None:
            return msg_page(request, tr("Sua conta ainda não foi criada. Saia e entre de novo com o usuário admin."))
        return None

    @app.post("/profile/name")
    def profile_name(request: Request, name: str = Form(""), user: str = Form(""), current: str = Form("")):
        if (r := no_account(request)) is not None:
            return r
        if not confirm_current(request, current):  # trocar o usuário sem a senha poderia trancar o dono fora
            return wrong_current(request)
        try:
            account.update_profile(data_dir, user, name)
        except ValueError as e:
            return msg_page(request, tr(str(e)))
        return back(request, "name")

    @app.post("/profile/password")
    def profile_password(request: Request, current: str = Form(""), new: str = Form(""), repeat: str = Form("")):
        if (r := no_account(request)) is not None:
            return r
        if new != repeat:
            return msg_page(request, tr("As senhas não são iguais"))
        if len(new) < account.MIN_PASSWORD:
            return msg_page(request, tr("A senha nova precisa ter pelo menos 8 caracteres"))
        if not confirm_current(request, current):
            return wrong_current(request)
        account.change_password(data_dir, current, new)
        return back(request, "password")  # cookie novo: este aparelho continua, os outros caem

    @app.post("/profile/code")
    def profile_code(request: Request, current: str = Form("")):
        if (r := no_account(request)) is not None:
            return r
        if not confirm_current(request, current):
            return wrong_current(request)
        return code_page(request, account.new_code(data_dir), tr("Novo código de recuperação"),
                         tr("O código anterior não vale mais."), "/settings#perfil")

    @app.post("/profile/logout-all")
    def profile_logout_all(request: Request):
        if (r := no_account(request)) is not None:
            return r
        account.bump(data_dir)
        return back(request, "logout")  # este aparelho segue conectado
