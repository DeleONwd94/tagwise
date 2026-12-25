"""Interface web local (FastAPI + Jinja2 + HTMX)."""
import json
from concurrent.futures import ThreadPoolExecutor
import os
import string
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import threading
import time

from starlette.concurrency import run_in_threadpool
from mlo import __version__, account, albums, analyze, auth, config, covers, db, estimate, online, organize, settings, updater
from mlo import auto, librarycheck, mb, scanner
from mlo.auto import AutoOrganizer
from mlo import i18n
from mlo.i18n import tr
from mlo.fingerprint import fpcalc_path as fingerprint_ok
from mlo import discard, quicksetup, sound
from mlo.jobs import SCOPES, SEARCHABLE, JobRunner
from mlo.live import DONE as LIVE_DONE, LIVE, STAGES as LIVE_STAGES
from mlo.tags import EXTRA_KEYS, EXTRA_PT, TAG_KEYS

BULK_KEYS = ("artist", "albumartist", "album", "date", "genre", "discnumber", "label", "releasetype")

STATUS_PT = {"queued": "Na fila", "running": "Em andamento", "paused": "Pausado",
             "completed": "Concluído", "failed": "Falhou", "cancelled": "Cancelado",
             "interrupted": "Interrompido"}
KIND_PT = {"scan": "Análise", "organize": "Organização", "undo": "Desfazer", "identify": "Busca online",
           "covers": "Busca de capas", "confirm": "Segunda opinião", "albums": "Identificação de álbuns",
           "quality": "Checagem de qualidade", "fingerprint": "Reconhecimento pelo som", "lyrics": "Busca de letras",
           "sound": "Leitura do som e qualidade"}
BACKGROUND = ("sound", "covers", "lyrics")  # rodam sozinhas e não disputam as propostas com a reanálise
EXTRA_KINDS = ("albums", "quality", "fingerprint", "lyrics")
FIELDS_PT = {"artist": "Artista", "title": "Título", "album": "Álbum", "albumartist": "Artista do álbum",
             "date": "Ano", "tracknumber": "Faixa", "discnumber": "Disco", "genre": "Gênero"}
PAGE = 300

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.globals.update(status_pt=lambda s: tr(STATUS_PT.get(s, s)), kind_pt=lambda k: tr(KIND_PT.get(k, k)),
                             fields_pt=FIELDS_PT, patterns=organize.PATTERNS, tempo=lambda s: tr(estimate.fmt(s)))
templates.env.filters["tr"] = tr
templates.env.globals.update(html_lang=lambda: i18n.HTML_LANG[i18n.lang()], js_dict=lambda: i18n.catalog(i18n.lang())["js"],
                             languages=i18n.LANGS, current_lang=i18n.lang)
templates.env.filters["fromjson"] = lambda s: json.loads(s) if s else []
templates.env.filters["dur"] = lambda d: f"{int(d // 60)}:{int(d % 60):02d}" if d else ""
templates.env.filters["fname"] = lambda p: Path(p).name if p else ""
templates.env.filters["fdir"] = lambda p: str(Path(p).parent) if p else ""
templates.env.globals["source_pt"] = templates.env.filters["source_pt"] = lambda s: online.SOURCES.get(s, s)
templates.env.globals["app_version"] = __version__
templates.env.filters["same"] = lambda a, b: analyze.key(a) == analyze.key(b)
templates.env.globals["extra_pt"] = EXTRA_PT
templates.env.globals["buy_links"] = albums.buy_links
templates.env.globals["active_sources"] = online.active_sources
templates.env.globals["server_mode"] = config.server
templates.env.globals["login_on"] = config.server


def _localtime(iso: str | None) -> str:
    """'2026-12-15T13:00:00+00:00' (UTC, como no banco) -> '15/12 10:00' no horário do servidor."""
    from datetime import datetime
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%d/%m %H:%M")
    except (TypeError, ValueError):
        return iso or ""


templates.env.filters["localtime"] = _localtime


def _techinfo(r: dict) -> str:
    """'FLAC · 24-bit/96 kHz' ou 'MP3 · 320 kbps'."""
    ext = (r.get("ext") or "").upper().replace(".", "")
    lossless = (r.get("ext") or "").lower() in (".flac", ".wav", ".aiff", ".aif", ".ape", ".wv")
    if lossless and r.get("samplerate"):
        bits = f"{r['bits']}-bit/" if r.get("bits") else ""
        return f"{ext} · {bits}{r['samplerate'] / 1000:g} kHz"
    if r.get("bitrate"):
        return f"{ext} · {r['bitrate']} kbps"
    return ext


templates.env.filters["techinfo"] = _techinfo

PICK_SCRIPT = r"""
import tkinter as tk
from tkinter import filedialog
r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True); r.update()
p = filedialog.askdirectory(title='Escolha a pasta', mustexist=True)
print(p or '', end='')
"""


def create_app(data_dir: Path | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        base = Path(data_dir) if data_dir else config.data_dir()
        base.mkdir(parents=True, exist_ok=True)
        db_path = base / "library.db"
        c = db.connect(db_path)
        db.migrate(c)
        # análises feitas antes da Fase 2 ainda não têm propostas
        for (jid,) in c.execute("SELECT DISTINCT f.job_id FROM files f LEFT JOIN proposals p ON p.file_id=f.id "
                                "WHERE p.file_id IS NULL AND f.job_id IS NOT NULL").fetchall():
            analyze.analyze_job(c, jid)
        app.state.first_job = c.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM jobs").fetchone()[0]
        c.close()
        app.state.db_path = db_path
        app.state.data_dir = base
        online.set_keys(settings.load(base))
        organize.set_custom(settings.load(base).get("custom_pattern"))
        i18n.set_lang(settings.load(base)["language"])
        i18n.use_templates(templates.env)
        mb.use_cache(base / "musicbrainz.db")
        app.state.runner = JobRunner(db_path)
        app.state.runner.auto_extras_on = lambda: bool(settings.load(base)["auto_extras"])

        def skip_dirs() -> list[Path]:
            """Não entram nas análises: descarte, lixeira e, na configuração rápida, a biblioteca (já organizada)
            quando se analisa a pasta de cima. Analisar a própria biblioteca continua funcionando."""
            s = settings.load(base)
            keys = ("discard_dir", "trash_dir", *(("default_dest",) if s["setup_base"] else ()))
            return [Path(v) for k in keys if (v := str(s.get(k) or "").strip())]
        app.state.runner.skip_dirs = skip_dirs
        app.state.runner.recover_interrupted()
        # NAS: a pasta vigiada é organizada sozinha (só o que tem certeza)
        app.state.auto = AutoOrganizer(app.state.runner, base) if config.server() else None
        app.state.check = librarycheck.LibraryCheck(app.state.runner, base) if config.server() else None
        if app.state.auto:
            app.state.auto.start()
            app.state.check.start()
        yield
        if app.state.auto:
            app.state.auto.stop()
            app.state.check.stop()

    app = FastAPI(title="Tagwise", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
    if config.server():  # NAS/Docker: senha (ou só rede local) e só as pastas permitidas
        auth.install(app, Path(data_dir) if data_dir else config.data_dir())
    else:  # janela do Windows: um site aberto no navegador não pode mandar POST (apagar, esvaziar lixeira...)
        @app.middleware("http")
        async def desktop_same_origin(request: Request, call_next):
            if request.method not in ("GET", "HEAD", "OPTIONS") and not auth.same_origin(request.headers):
                return PlainTextResponse(tr("Pedido de outro site recusado"), 403)
            return await call_next(request)

    def server_404() -> None:
        """Coisas que só fazem sentido no Windows (janela de pastas, Explorer, atualizador)."""
        if config.server():
            raise HTTPException(404)

    def runner(request: Request) -> JobRunner:
        return request.app.state.runner

    def conn(request: Request):
        return db.connect(request.app.state.db_path)

    def prefs(request: Request) -> dict:
        return settings.load(request.app.state.data_dir)

    def since(request: Request) -> int:
        """Primeira tarefa a mostrar: só as desta sessão se a "tela limpa" estiver ligada."""
        return request.app.state.first_job if prefs(request)["clean_start"] else 0

    def latest_scan(request: Request) -> int | None:
        c = conn(request)
        try:
            r = c.execute("SELECT id FROM jobs WHERE kind='scan' AND status='completed' AND id>=? "
                          "ORDER BY id DESC LIMIT 1", (since(request),)).fetchone()
            return r[0] if r else None
        finally:
            c.close()

    def render(request: Request, name: str, ctx: dict, status: int = 200):
        ctx.setdefault("nav_job", latest_scan(request))
        return templates.TemplateResponse(request, name, ctx, status_code=status)

    def job_or_404(request: Request, job_id: int) -> dict:
        job = runner(request).get(job_id)
        if not job:
            raise HTTPException(404, tr("Tarefa não encontrada"))
        job["params_d"] = json.loads(job.get("params") or "{}")
        job["roots_l"] = json.loads(job.get("roots") or "[]")
        return job

    def stats(request: Request, job_id: int) -> dict:
        c = conn(request)
        try:
            r = c.execute(
                """SELECT COUNT(*) total,
                     SUM(f.error IS NOT NULL) errors,
                     SUM(p.dup_of IS NOT NULL) dups,
                     SUM(f.error IS NULL AND p.dup_of IS NULL AND p.confidence < 90) issues,
                     SUM(f.error IS NULL AND p.dup_of IS NULL AND p.confidence >= 90) ok,
                     SUM(p.source!='local') online,
                     SUM(p.source!='local' AND p.confidence < 100 AND p.edited=0 AND f.error IS NULL) to_confirm,
                     SUM(f.quality IS NOT NULL AND f.quality != '[]') quality_bad,
                     SUM(f.hold='review') flagged,
                     SUM(f.quality IS NOT NULL) quality_done,
                     SUM(p.lyrics IS NOT NULL) lyrics,
                     SUM(p.issues LIKE '%"Online diz:%') diffs,
                     COUNT(DISTINCT p.albumartist) artists,
                     COUNT(DISTINCT p.albumartist || '|' || COALESCE(p.album,'')) albums,
                     SUM(f.size) size, SUM(f.duration) duration
                   FROM files f LEFT JOIN proposals p ON p.file_id=f.id WHERE f.job_id=?""",
                (job_id,)).fetchone()
            d = {k: (r[k] or 0) for k in r.keys()}
            d["formats"] = [dict(x) for x in c.execute(
                "SELECT ext, COUNT(*) n FROM files WHERE job_id=? GROUP BY ext ORDER BY n DESC", (job_id,))]
            a = c.execute("SELECT COUNT(*) n, SUM(matched > 0) found, SUM(matched > 0 AND matched < nb_tracks) "
                          "incomplete FROM albums WHERE job_id=?", (job_id,)).fetchone()
            d.update(albums_checked=a["n"] or 0, albums_found=a["found"] or 0, albums_incomplete=a["incomplete"] or 0)
            return d
        finally:
            c.close()

    def estimates(request: Request, job_id: int) -> dict:
        """Quantas músicas entram em cada ação e quanto tempo deve levar (segundos)."""
        scan = runner(request).get(job_id) or {}
        remote = any(organize.is_remote(Path(r)) for r in json.loads(scan.get("roots") or "[]"))
        c = conn(request)
        try:
            one = lambda w: c.execute("SELECT COUNT(*) FROM files f JOIN proposals p ON p.file_id=f.id "
                                      f"WHERE f.job_id=? AND f.error IS NULL AND {w}", (job_id,)).fetchone()[0]
            n = {s: one(f"{SEARCHABLE} AND {w}") for s, w in SCOPES.items()}
            n["albums"] = c.execute(
                "SELECT COUNT(DISTINCT COALESCE(p.albumartist, p.artist) || '|' || p.album) FROM files f JOIN proposals p "
                "ON p.file_id=f.id WHERE f.job_id=? AND f.error IS NULL AND p.dup_of IS NULL", (job_id,)).fetchone()[0]
            n["quality"] = one("f.quality IS NULL")
            n["fingerprint"] = one("p.edited=0 AND p.source='local'")
            n["lyrics"] = one("p.dup_of IS NULL AND p.lyrics IS NULL AND p.title IS NOT NULL")
            n["confirm"] = one("p.source!='local' AND p.confidence < 100 AND p.edited=0")
            t = {k: n[k] * estimate.per_item(c, k, {}, remote)
                 for k in ("albums", "quality", "fingerprint", "lyrics", "confirm")}
            fast = estimate.per_item(c, "identify", {"fast": True})
            full = estimate.per_item(c, "identify", {"fast": False})
        finally:
            c.close()
        return {"n": n, "t": t, "fast": fast, "full": full}

    def busy_with(request: Request, scan_job: int) -> bool:
        """Há tarefa em andamento mexendo nesta análise?"""
        for j in runner(request).list_jobs(1000):
            if j["status"] in ("running", "paused", "queued") and j["kind"] not in BACKGROUND:
                if j["id"] == scan_job or json.loads(j["params"] or "{}").get("scan_job") == scan_job:
                    return True
        return False

    # ---------- início ----------
    def home_page(request: Request, error: str | None = None, roots: str = "", status: int = 200,
                  setup_form: dict | None = None, setup_error: str | None = None):
        nav = latest_scan(request)
        start = since(request)
        jobs = [j for j in runner(request).list_jobs(15) if j["id"] >= start]
        s = prefs(request)
        show = setup_form is not None or not error and quicksetup.pending(s, bool(runner(request).list_jobs(1)))
        if not roots and not error and s["setup_base"] and s["auto_watch"]:  # a Entrada já vem escolhida se tem algo
            try:
                roots = s["auto_watch"] if any(Path(s["auto_watch"]).iterdir()) else ""
            except OSError:
                pass
        return render(request, "index.html",
                      {"jobs": jobs, "error": error, "roots": roots, "clean": bool(start),
                       "setup": (setup_form or quicksetup.suggest()) if show else None, "setup_error": setup_error,
                       "names": {**{k: quicksetup.name(k) for k in quicksetup.NAMES},
                                 **{k: scanner.special_name(k, Path()) for k in scanner.SPECIAL}},
                       "ready": request.query_params.get("ready") == "1" and s,
                       "nav_job": nav, "stats": stats(request, nav) if nav else None}, status)

    @app.post("/quick-setup")
    def quick_setup(request: Request, base: str = Form(""), library: str = Form(""), inbox: str = Form(""),
                    auto_on: str = Form(""), skip: str = Form("")):
        if skip:
            settings.save(request.app.state.data_dir, {"setup_done": True})
            return RedirectResponse("/", status_code=303)
        try:
            folders = quicksetup.plan(base, library, inbox)
            live = [folders[k] for k in ("library", "inbox", "review") if k in folders]
            for k in ("discard", "trash"):  # as mesmas travas da troca manual em Configurações
                if k in folders:
                    other = [folders["trash" if k == "discard" else "discard"]] if "trash" in folders else []
                    why = discard.folder_problem(folders[k], live + _protected(request), other)
                    if why:
                        raise quicksetup.SetupError(why)
            quicksetup.create(folders)
        except quicksetup.SetupError as e:
            form = {"base": base, "library": library, "inbox": inbox, "auto": bool(auto_on)}
            return home_page(request, status=400, setup_form=form, setup_error=str(e))
        settings.save(request.app.state.data_dir, quicksetup.values(folders, bool(auto_on)))
        return RedirectResponse("/?ready=1", status_code=303)

    # ---------- instalar como app (PWA) ----------
    @app.get("/manifest.webmanifest")
    def manifest():
        icons = [{"src": f"/static/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any maskable"}
                 for n in (192, 512)]
        return JSONResponse({"name": "Tagwise", "short_name": "Tagwise", "start_url": "/", "scope": "/",
                             "display": "standalone", "background_color": "#060908", "theme_color": "#121816",
                             "icons": icons}, media_type="application/manifest+json")

    @app.get("/sw.js")
    def service_worker():
        return FileResponse(Path(__file__).parent / "static" / "sw.js", media_type="text/javascript",
                            headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})

    @app.get("/health")
    def health():
        return {"ok": True, "version": __version__}

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, setup: str = ""):
        return home_page(request, setup_form=quicksetup.suggest() if setup else None)

    @app.post("/scan")
    def scan(request: Request, roots: str = Form("")):
        paths = [Path(line.strip().strip('"')) for line in roots.splitlines() if line.strip()]
        outside = [p for p in paths if not config.allowed(p)]
        if outside:
            return home_page(request, f"Pasta fora das pastas permitidas: {outside[0]}", roots, 400)
        bad = [p for p in paths if not p.is_dir()]
        if not paths or bad:
            msg = f"Pasta não encontrada: {bad[0]}" if bad else "Informe ao menos uma pasta."
            return home_page(request, msg, roots, 400)
        job_id = runner(request).start_scan(paths)
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)

    # ---------- escolher pasta ----------
    @app.post("/api/pick-folder")
    def pick_folder():
        server_404()
        if config.window is not None:  # janela própria: usa o seletor nativo dela
            import webview
            try:
                res = config.window.create_file_dialog(webview.FileDialog.FOLDER)
            except Exception as e:
                return JSONResponse({"error": tr(f"{type(e).__name__}: {e}")}, 500)
            return {"path": str(Path(res[0])) if res else ""}
        try:
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            out = subprocess.run([sys.executable, "-c", PICK_SCRIPT], capture_output=True, text=True,
                                 timeout=600, creationflags=flags, encoding="utf-8")
            if out.returncode != 0:
                return JSONResponse({"error": tr("Janela de pastas indisponível")}, 500)
            return {"path": str(Path(out.stdout)) if out.stdout.strip() else ""}
        except Exception as e:
            return JSONResponse({"error": tr(f"{type(e).__name__}: {e}")}, 500)

    # ---------- configurações ----------
    def _trash_ctx(request: Request) -> dict:
        d = str(prefs(request).get("trash_dir") or "").strip()
        n, size = discard.trash_usage(Path(d)) if d and Path(d).is_dir() else (0, 0)
        mb = size / 1048576
        return {"trash_n": n, "trash_size": f"{mb:.1f} MB" if mb >= 1 else f"{size / 1024:.0f} KB"}

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, saved: str = "", cleared: str = "", perr: str = ""):
        c = conn(request)
        try:
            n_jobs = c.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
            n_files = c.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        finally:
            c.close()
        return render(request, "settings.html", {
            "s": prefs(request), "jobs": runner(request).list_jobs(200), "n_jobs": n_jobs,
            "n_files": n_files, "saved": saved, "cleared": cleared, "perr": perr,
            "fpcalc": bool(fingerprint_ok()), **_trash_ctx(request),
            "disabled": [(online.SOURCES.get(k, k), v) for k, v in online.DISABLED.items()],
            "acct": account.load(request.app.state.data_dir) if config.server() else None})

    @app.post("/settings")
    async def settings_save(request: Request):
        f = await request.form()
        pat = f.get("default_pattern")
        dest = str(f.get("default_dest") or "").strip().strip('"')
        if dest and not config.allowed(Path(dest)):
            raise HTTPException(400, tr("Pasta de destino fora das pastas permitidas"))
        auto_vals = {}
        if "auto_interval" in f:  # a seção só aparece no modo servidor
            folders = {k: str(f.get(k) or "").strip().strip('"') for k in ("auto_watch", "auto_dest", "auto_hold")}
            if any(v and not config.allowed(Path(v)) for v in folders.values()):
                raise HTTPException(400, tr("Pasta fora das pastas permitidas"))
            try:
                every = int(str(f.get("auto_interval") or "").strip())
            except ValueError:
                every = settings.DEFAULTS["auto_interval"]
            apat = f.get("auto_pattern")
            auto_vals = {**folders, "auto_enabled": bool(f.get("auto_enabled")),
                         "auto_pattern": apat if apat in organize.PATTERNS else "artist_album",
                         "auto_interval": max(1, min(every, 24 * 60))}
        settings.save(request.app.state.data_dir, {
            "clean_start": bool(f.get("clean_start")),
            "default_dest": dest,
            "default_mode": "move" if f.get("default_mode") == "move" else "copy",
            "default_pattern": pat if pat in organize.PATTERNS else "artist_album",
            "extras_images": bool(f.get("extras_images")),
            "extras_lyrics": bool(f.get("extras_lyrics")),
            "discogs_token": str(f.get("discogs_token") or "").strip(),
            "lastfm_key": str(f.get("lastfm_key") or "").strip(),
            "vagalume_key": str(f.get("vagalume_key") or "").strip(),
            "language": f.get("language") if f.get("language") in i18n.LANGS else prefs(request)["language"],
            "auto_extras": bool(f.get("auto_extras")),
            "acoustid_key": str(f.get("acoustid_key") or "").strip(),
            **auto_vals,
        })
        perr = ""
        if "custom_pattern" in f:
            tpl = str(f.get("custom_pattern") or "").strip()
            perr = organize.check_pattern(tpl) or ""
            if not perr:
                settings.save(request.app.state.data_dir, {"custom_pattern": tpl})
        i18n.set_lang(prefs(request)["language"])
        i18n.use_templates(templates.env)
        online.set_keys(prefs(request))
        organize.set_custom(prefs(request).get("custom_pattern"))
        return RedirectResponse("/settings?saved=1" + (f"&perr={quote(perr)}" if perr else ""), status_code=303)

    # ---------- organização automática (modo servidor) ----------
    @app.get("/auto", response_class=HTMLResponse)
    def auto_page(request: Request, msg: str = "", cmsg: str = ""):
        a = request.app.state.auto
        if a is None:
            raise HTTPException(404)
        nxt = a.next_run()
        when = None
        if nxt is not None:
            from datetime import datetime
            when = datetime.fromtimestamp(nxt).strftime("%d/%m %H:%M") if nxt > time.time() else tr("agora")
        return render(request, "auto.html", {"s": prefs(request), "runs": a.runs(20), "running": a.running(),
                                             "next_run": when, "msg": msg, "cmsg": cmsg, **_check_ctx(request)})

    def _check_ctx(request: Request) -> dict:
        k = request.app.state.check
        cur, nxt = k.pending(), k.next_run()
        job = None
        if cur:  # a tarefa da etapa atual, para a barra de progresso
            job = next((j for j in runner(request).list_jobs(30) if j["status"] in JobRunner.ACTIVE and (
                j["id"] == cur["scan_job"] or json.loads(j["params"] or "{}").get("scan_job") == cur["scan_job"])), None)
        return {"check": cur, "check_job": job, "checks": k.checks(),
                "check_step": librarycheck.STEP_PT[cur["step"]] if cur else "",
                "check_n": librarycheck.STEPS.index(cur["step"]) + 1 if cur else 0,
                "check_next": nxt.strftime("%d/%m %H:%M") if nxt else None}

    def _check(request: Request) -> librarycheck.LibraryCheck:
        k = request.app.state.check
        if k is None:
            raise HTTPException(404)
        return k

    @app.post("/auto/check/settings")
    async def check_settings(request: Request):
        _check(request)
        f = await request.form()

        def number(k, lo, hi):
            try:
                return max(lo, min(int(str(f.get(k) or "").strip()), hi))
            except ValueError:
                return settings.DEFAULTS[k]
        on, was = bool(f.get("check_enabled")), prefs(request)["check_enabled"]
        settings.save(request.app.state.data_dir, {
            "check_enabled": on, "check_mode": "all" if f.get("check_mode") == "all" else "new",
            "check_day": number("check_day", 1, 28), "check_hour": number("check_hour", 0, 23),
            **({"check_since": time.time()} if on and not was else {})})
        return RedirectResponse("/auto?cmsg=saved#varredura", status_code=303)

    @app.post("/auto/check/start")
    def check_start(request: Request, mode: str = Form("new")):
        ok = _check(request).begin(mode)
        return RedirectResponse(f"/auto?cmsg={'started' if ok else 'busy'}#varredura", status_code=303)

    @app.post("/auto/check/stop")
    def check_stop(request: Request):
        _check(request).cancel()
        return RedirectResponse("/auto#varredura", status_code=303)

    @app.get("/auto/check/{check_id}", response_class=HTMLResponse)
    def check_report(request: Request, check_id: int, msg: str = ""):
        k = _check(request)
        check = k.get(check_id)
        if not check or check["status"] != "done":
            raise HTTPException(404)
        return render(request, "check.html", {"check": check, "msg": msg, "applying": k.applying,
                                              "show": librarycheck.SHOW})

    @app.post("/auto/check/{check_id}/apply")
    async def check_apply(request: Request, check_id: int):
        k = _check(request)
        f = await request.form(max_fields=5000)

        def ids(name):
            return [int(v) for v in f.getlist(name) if str(v).isdigit()]
        res = await run_in_threadpool(k.apply, check_id, str(f.get("kind") or ""), ids("id"), ids("keep"))
        if res == "bad":
            raise HTTPException(404)
        return RedirectResponse(f"/auto/check/{check_id}?msg={res}", status_code=303)

    @app.post("/auto/run-now")
    def auto_run_now(request: Request):
        a = request.app.state.auto
        if a is None:
            raise HTTPException(404)
        if a.running():
            return RedirectResponse("/auto?msg=busy", status_code=303)
        threading.Thread(target=a.run_once, daemon=True, name="tagwise-auto-now").start()
        return RedirectResponse("/auto?msg=started", status_code=303)

    @app.post("/api/test-key/{source}")
    def test_key(request: Request, source: str, value: str = Form("")):
        if source not in online.KEY_SOURCES:
            raise HTTPException(404)
        saved = dict(online.KEYS)
        online.KEYS[online.KEY_SOURCES[source]] = value.strip()
        try:
            err = online.test_key(source) if value.strip() else "cole a chave primeiro"
        finally:
            online.KEYS.clear(); online.KEYS.update(saved)
        return {"ok": not err, "error": tr(err)}

    @app.post("/settings/clear-history")
    def clear_history(request: Request):
        """Apaga análises, tarefas e o registro de organizações (não toca em nenhuma música)."""
        runner(request)._stop_sound(BACKGROUND)  # pode ser refeita: não impede de limpar
        busy = [j for j in runner(request).list_jobs(1000) if j["status"] in ("running", "paused", "queued")]
        if busy:
            return RedirectResponse("/settings?cleared=busy", status_code=303)
        c = conn(request)
        try:
            with c:
                for t in ("operations", "proposals", "tags_original", "files", "jobs", "library_checks", "check_kept"):
                    c.execute(f"DELETE FROM {t}")
            c.execute("VACUUM")
        finally:
            c.close()
        request.app.state.first_job = 1  # os números das tarefas recomeçam do 1
        return RedirectResponse("/settings?cleared=1", status_code=303)

    # ---------- atualização ----------
    @app.get("/api/update")
    def update_check(force: bool = False):
        server_404()
        info = updater.check(force)
        return {**info, "can_install": updater.frozen()}

    @app.post("/api/update/install")
    def update_install():
        server_404()
        info = updater.check()
        if not (info.get("newer") and info.get("url")):
            return JSONResponse({"error": tr("Nenhuma versão nova encontrada")}, 400)
        if not updater.frozen():
            return JSONResponse({"error": tr("Atualização automática só no app instalado")}, 400)
        try:
            updater.download_and_run(info["url"])
        except Exception as e:
            return JSONResponse({"error": tr(f"Falha ao baixar ({type(e).__name__})")}, 502)

        def bye():  # fecha o app para o instalador poder trocar os arquivos
            if config.window is not None:
                try:
                    config.window.destroy()
                except Exception:
                    pass
            os._exit(0)
        threading.Timer(1.5, bye).start()
        return {"ok": True}

    @app.get("/api/dirs")
    def list_dirs(path: str = ""):
        if config.server():  # só as pastas permitidas, sem atalhos nem unidades
            if not path:
                return {"path": "", "parent": None, "shortcuts": [],
                        "dirs": [{"name": str(r), "path": str(r)} for r in config.roots()]}
            if not config.allowed(Path(path)):
                return JSONResponse({"error": tr("Pasta fora das pastas permitidas")}, 403)
        home = Path.home()
        shortcuts = [{"name": tr(n), "path": str(p)} for n, p in
                     [("Início", home), ("Área de Trabalho", home / "Desktop"),
                      ("Músicas", home / "Music"), ("Downloads", home / "Downloads")] if p.is_dir()]
        if not path:
            if os.name == "nt":
                drives = [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
            else:
                drives = ["/"]
            return {"path": "", "parent": None, "shortcuts": shortcuts,
                    "dirs": [{"name": d, "path": d} for d in drives]}
        p = Path(path)
        if not p.is_dir():
            return JSONResponse({"error": tr("Pasta não encontrada")}, 404)
        try:
            dirs = sorted((x for x in p.iterdir() if x.is_dir() and not x.name.startswith((".", "$"))),
                          key=lambda x: x.name.lower())
        except PermissionError:
            dirs = []
        parent = str(p.parent) if p.parent != p else ""
        if config.server() and not config.allowed(p.parent):
            parent = ""  # acima de uma pasta permitida: volta para a lista delas
        return {"path": str(p), "parent": parent, "shortcuts": shortcuts,
                "dirs": [{"name": d.name, "path": str(d)} for d in dirs]}

    @app.post("/api/open")
    def open_folder(path: str = Form(...)):
        server_404()
        p = Path(path)
        target = p if p.is_dir() else p.parent
        if not target.exists():
            return JSONResponse({"error": tr("Pasta não existe")}, 404)
        if os.name == "nt":
            if p.is_file():
                subprocess.Popen(["explorer", "/select,", str(p)])
            else:
                os.startfile(str(target))  # noqa: S606
        return {"ok": True}

    # ---------- tarefas ----------
    def status_ctx(request: Request, job: dict) -> dict:
        ctx = {"job": job}
        t = runner(request).timer(job["id"])
        live = job["status"] in ("running", "paused", "queued")
        job["elapsed"] = t.elapsed() if t and live else (job.get("elapsed") or 0)
        if live:
            c = conn(request)
            try:
                ctx["left"] = estimate.left(c, job, t)
            finally:
                c.close()
        ctx["live_kinds"] = LIVE_KINDS
        if job["kind"] == "scan" and job["status"] == "completed":
            ctx["est"] = estimates(request, job["id"])
        if job["kind"] == "identify" and job["status"] == "completed":
            ctx["est"] = estimates(request, job["params_d"]["scan_job"])
        return ctx

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    def job_page(request: Request, job_id: int):
        return render(request, "job.html", status_ctx(request, job_or_404(request, job_id)))

    @app.get("/jobs/{job_id}/status", response_class=HTMLResponse)
    def job_status(request: Request, job_id: int):
        job = job_or_404(request, job_id)
        ctx = status_ctx(request, job)
        if job["status"] in ("completed", "cancelled", "failed") and job["kind"] in ("organize", "undo"):
            ref = job["params_d"].get("of", job_id)
            c = conn(request)
            try:
                ctx["op_counts"] = {r[0]: r[1] for r in c.execute(
                    "SELECT status, COUNT(*) FROM operations WHERE job_id=? GROUP BY status", (ref,))}
                ctx["op_errors"] = [dict(r) for r in c.execute(
                    "SELECT src, dst, error FROM operations WHERE job_id=? AND error IS NOT NULL LIMIT 50",
                    (ref,))]
            finally:
                c.close()
        resp = templates.TemplateResponse(request, "_status.html", ctx)
        if job["status"] not in ("running", "paused", "queued"):
            resp.headers["HX-Trigger"] = "job-finished"
        return resp

    LIVE_KINDS = ("scan", "identify", "fingerprint", "sound", "covers", "lyrics", "quality", "albums", "confirm")

    def live_scan(job: dict) -> int:
        return job["id"] if job["kind"] == "scan" else int(job["params_d"].get("scan_job") or 0)

    def live_info(c, scan: int, snap: list[dict]) -> dict:
        """file_id -> dados da música para as chaves do painel (id da música ou caminho)."""
        ids = [e["key"] for e in snap if isinstance(e["key"], int)]
        paths = [e["key"] for e in snap if isinstance(e["key"], str)]
        sql = ("SELECT f.id, f.path, p.title, p.artist, p.album, p.albumartist, p.tracknumber, p.confidence, p.cover "
               "FROM files f LEFT JOIN proposals p ON p.file_id=f.id WHERE f.job_id=? AND (")
        out: dict = {}
        conds, args = [], [scan]
        if ids:
            conds.append(f"f.id IN ({','.join('?' * len(ids))})"); args += ids
        if paths:
            conds.append(f"f.path IN ({','.join('?' * len(paths))})"); args += paths
        if not conds:
            return out
        for r in c.execute(sql + " OR ".join(conds) + ")", args):
            out[r["id"]] = out[r["path"]] = dict(r)
        return out

    def live_merge(snap: list[dict], info: dict) -> list[dict]:
        """A análise registra a música pelo caminho e as tarefas seguintes pelo id: junta numa linha só."""
        out, by_id = [], {}
        for e in snap:
            i = info.get(e["key"])
            if not i:
                out.append(e)
                continue
            m = by_id.get(i["id"])
            if m is None:
                by_id[i["id"]] = m = {**e, "key": i["id"], "stages": {s["stage"]: s for s in e["stages"]}}
                out.append(m)
                continue
            m["running"] = m["running"] or e["running"]
            m["verdict"] = m["verdict"] or e["verdict"]
            m["t"] = max(m["t"], e["t"])
            for s in e["stages"]:
                if s["stage"] not in m["stages"] or s["state"] == "run":
                    m["stages"][s["stage"]] = s
        order = [k for k, _ in LIVE_STAGES]
        for m in out:
            if isinstance(m["stages"], dict):
                m["stages"] = sorted(m["stages"].values(), key=lambda s: order.index(s["stage"]) if s["stage"] in order else 99)
        out.sort(key=lambda r: (not r["running"], -r["t"]))
        return out

    @app.get("/jobs/{job_id}/live", response_class=HTMLResponse)
    def job_live(request: Request, job_id: int, view: str = "list"):
        job = job_or_404(request, job_id)
        scan = live_scan(job)
        snap = LIVE.snapshot(scan, 200)
        active = job["status"] in ("running", "paused", "queued")
        c = conn(request)
        try:
            info = live_info(c, scan, snap)
            snap = live_merge(snap, info)
            ctx = {"job": job, "active": active, "labels": dict(LIVE_STAGES), "done": LIVE_DONE}
            if view == "albums":
                ctx["albums"], ctx["loose"] = live_albums(c, scan, snap, info)
                name = "_live_albums.html"
            else:
                rows = []
                for e in snap[:50]:
                    i = info.get(e["key"]) or {}
                    verdict = e["verdict"]
                    if not verdict and not e["running"] and i.get("confidence") is not None:
                        verdict = "Pronta" if i["confidence"] >= 90 else "Revisar"
                    rows.append({**e, "verdict": verdict, "sub": i.get("album") or i.get("artist") or "",
                                 "name": e["name"]})
                ctx["rows"] = rows
                name = "_live.html"
        finally:
            c.close()
        return templates.TemplateResponse(request, name, ctx)

    MOVE_KINDS = ("organize", "undo")

    def _rel(p: str, root: str | None) -> str:
        """Caminho mostrado no quadro: relativo à pasta de destino quando der (mais curto)."""
        try:
            return str(Path(p).relative_to(root)) if root else p
        except ValueError:
            return p

    def _kind_icon(op: dict) -> str:
        if op["src"].startswith(organize.LRCLIB):
            return "📝"
        if op.get("file_id"):
            return "🎵"
        ext = Path(op["dst"]).suffix.lower()
        return "🖼" if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp") else "📝" if ext in (".lrc", ".txt") else "📄"

    @app.get("/jobs/{job_id}/moves", response_class=HTMLResponse)
    def job_moves(request: Request, job_id: int, view: str = "tracks"):
        """Quadro “movendo agora” da organização (e do desfazer): por faixa, por pasta ou só problemas."""
        job = job_or_404(request, job_id)
        if job["kind"] not in MOVE_KINDS:
            raise HTTPException(404)
        undo = job["kind"] == "undo"
        ref = int(job["params_d"].get("of", job_id)) if undo else job_id
        ok_st, wait_st = ("undone", "done") if undo else ("done", "pending")
        active = job["status"] in ("running", "paused", "queued")
        moving = runner(request).moving(job_id)
        c = conn(request)
        try:
            org = job_or_404(request, ref) if undo else job
            root = (org.get("roots_l") or [None])[0]
            ops = [dict(r) for r in c.execute(
                "SELECT id, file_id, src, dst, mode, status, error FROM operations WHERE job_id=? ORDER BY id", (ref,))]
        finally:
            c.close()
        if undo and job["params_d"].get("op_ids") is not None:
            keep = set(job["params_d"]["op_ids"])
            ops = [o for o in ops if o["id"] in keep]

        def state(o):
            if o["id"] in moving and active:
                return "run"
            if o["status"] == "error":
                return "bad"
            if o["status"] == ok_st:
                return "ok"
            return "wait" if o["status"] == wait_st else "other"

        for o in ops:
            o["state"] = state(o)
            o["icon"] = _kind_icon(o)
            a, b = (o["dst"], o["src"]) if undo else (o["src"], o["dst"])
            o["name"] = Path(b).name
            o["from"] = "letra baixada da internet" if a.startswith(organize.LRCLIB) else str(Path(a).parent)
            o["to"] = _rel(str(Path(b).parent), None if undo else root) or "."
            o["t"] = moving.get(o["id"])
        counts = {k: sum(1 for o in ops if o["state"] == k) for k in ("ok", "run", "wait", "bad")}
        ctx = {"job": job, "active": active, "counts": counts, "total": len(ops), "view": view,
               "verb": "Desfazendo" if undo else ("Copiando" if job["params_d"].get("mode") == "copy" else "Movendo"),
               "root": None if undo else root}
        if view == "folders":
            groups: dict = {}
            for o in ops:
                g = groups.setdefault(o["to"], {"to": o["to"], "n": 0, "ok": 0, "run": 0, "bad": 0, "last": 0, "first": o["id"]})
                g["n"] += 1
                g[o["state"]] = g.get(o["state"], 0) + 1
                if o["state"] in ("ok", "bad"):
                    g["last"] = max(g["last"], o["id"])
            for g in groups.values():
                g["pct"] = round(100 * (g["ok"] + g["bad"]) / g["n"]) if g["n"] else 0
                g["state"] = ("run" if g["run"] else "bad" if g["bad"] else "ok" if g["ok"] == g["n"]
                              else "part" if g["ok"] else "wait")
            order = {"run": 0, "part": 1, "bad": 2, "wait": 3, "ok": 4}
            rows = sorted(groups.values(), key=lambda g: (order[g["state"]], -g["last"] if g["state"] == "ok" else g["first"]))
            ctx["folders"], ctx["more"] = rows[:120], max(0, len(rows) - 120)
        elif view == "errors":
            ctx["rows"] = [o for o in ops if o["state"] == "bad" or o.get("error")]
        else:
            now_ = [o for o in ops if o["state"] == "run"]
            now_.sort(key=lambda o: o["t"] or 0)
            done = [o for o in ops if o["state"] in ("ok", "bad")]
            done.sort(key=lambda o: o["id"], reverse=True)
            nxt = [o for o in ops if o["state"] == "wait"]
            lim = 40 if active else 500
            ctx["now"], ctx["done"], ctx["next"] = now_, done[:lim], nxt[:8]
            ctx["more"] = max(0, len(done) - lim)
        return templates.TemplateResponse(request, "_moves.html", ctx)

    def live_albums(c, scan: int, snap: list[dict], info: dict):
        """Cartões de álbum (até 24, os com atividade mais recente primeiro) + quantas ainda sem álbum."""
        def gkey(r):
            return ((r.get("albumartist") or r.get("artist") or "").casefold().strip(), (r["album"] or "").casefold().strip())
        seen = {}  # id da música -> entrada do painel
        for e in snap:
            i = info.get(e["key"])
            if i:
                seen[i["id"]] = e
        wanted = {gkey(info[e["key"]]) for e in snap if info.get(e["key"]) and info[e["key"]].get("album")}
        loose = sum(1 for e in snap if info.get(e["key"]) and not info[e["key"]].get("album"))
        groups: dict = {}
        if wanted:
            names = sorted({info[e["key"]]["album"] for e in snap if info.get(e["key"]) and info[e["key"]].get("album")})
            for r in c.execute(
                    "SELECT f.id, p.title, p.artist, p.albumartist, p.album, p.tracknumber, p.tracktotal, p.date, p.cover "
                    "FROM proposals p JOIN files f ON f.id=p.file_id WHERE f.job_id=? AND f.error IS NULL "
                    "AND p.dup_of IS NULL AND p.album COLLATE NOCASE IN (" + ",".join("?" * len(names)) + ")",
                    [scan, *names]):
                r = dict(r)
                k = gkey(r)
                if k in wanted:
                    groups.setdefault(k, []).append(r)
        now_t = time.time()
        cards = []
        for k, rows in groups.items():
            def t_of(r):
                e = seen.get(r["id"])
                return e["t"] if e else 0
            rows.sort(key=lambda r: (t_of(r), str(r["tracknumber"] or "")), reverse=True)
            total = max([int(r["tracktotal"]) for r in rows if str(r["tracktotal"] or "").isdigit()] or [0])
            n = len(rows)
            first = next((r for r in rows if r["cover"]), rows[0])
            cover = first["cover"] if first["cover"] and not first["cover"].startswith("file:") else f"/files/{first['id']}/cover"
            tracks = [{"label": f"{r['tracknumber'] or ''} {r['title'] or ''}".strip(),
                       "new": bool(seen.get(r["id"])) and not seen[r["id"]]["running"] and now_t - seen[r["id"]]["t"] < 10,
                       "seen": r["id"] in seen} for r in rows[:3]]
            cards.append({"album": rows[0]["album"], "year": str(rows[0]["date"] or "")[:4], "n": n, "total": total,
                          "pct": min(100, round(100 * n / max(total, n))), "cover": cover, "tracks": tracks,
                          "t": max(t_of(r) for r in rows)})
        cards.sort(key=lambda x: -x["t"])
        return cards[:24], loose

    @app.post("/jobs/{job_id}/{action}")
    def job_action(request: Request, job_id: int, action: str):
        job = job_or_404(request, job_id)
        r = runner(request)
        if action == "undo":
            if job["kind"] != "organize":
                raise HTTPException(400)
            return RedirectResponse(f"/jobs/{r.start_undo(job_id)}", status_code=303)
        if action == "dedupe":
            if job["kind"] != "scan":
                raise HTTPException(400)
            if busy_with(request, job_id):
                return RedirectResponse(f"/review?job={job_id}&filter=dups&msg=busy", status_code=303)
            new = r.start_dedupe(job_id)
            return RedirectResponse(f"/jobs/{new}" if new else f"/review?job={job_id}&filter=dups&msg=nodups",
                                    status_code=303)
        actions ={"pause": r.pause, "resume": r.resume, "cancel": r.cancel,
                   "retry": r.resume_interrupted, "retry_failed": r.retry_failed}
        if action not in actions:
            raise HTTPException(404)
        actions[action](job_id)
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)

    # ---------- revisão ----------
    def row_ctx(request: Request, file_id: int) -> dict:
        c = conn(request)
        try:
            r = c.execute(
                """SELECT f.id, f.path, f.ext, f.duration, f.error, f.size, f.bitrate, f.samplerate, f.bits,
                     f.channels, f.quality, f.cutoff, f.hold, f.hold_note, f.gone,
                     t.artist t_artist, t.title t_title, t.album t_album, t.date t_date, t.tracknumber t_track,
                     p.* FROM files f LEFT JOIN tags_original t ON t.file_id=f.id
                     LEFT JOIN proposals p ON p.file_id=f.id WHERE f.id=?""", (file_id,)).fetchone()
            if not r:
                raise HTTPException(404)
            r = dict(r)
            r["has_lrc"] = any(Path(r["path"]).with_suffix(e).exists() for e in organize.LYRIC_EXTS)
            return {"r": r}
        finally:
            c.close()

    @app.get("/review", response_class=HTMLResponse)
    @app.get("/files", response_class=HTMLResponse)
    def review(request: Request, job: int | None = None, filter: str = "all", q: str = "", page: int = 1,
               msg: str = ""):
        job = job or latest_scan(request)
        if not job:
            return RedirectResponse("/", status_code=303)
        where = {"all": "1", "issues": "f.error IS NULL AND p.dup_of IS NULL AND p.confidence < 90",
                 "dups": "p.dup_of IS NOT NULL", "errors": "f.error IS NOT NULL",
                 "ok": "f.error IS NULL AND p.dup_of IS NULL AND p.confidence >= 90",
                 "online": "p.source!='local'", "diff": "p.issues LIKE '%\"Online diz:%'",
                 "notfound": "p.online_status IN ('notfound','failed') AND p.source='local'", "edited": "p.edited=1",
                 "unsure": "(p.online_status='unsure' OR p.issues LIKE '%\"Mesmo som de:%') AND p.edited=0",
                 "quality": "f.quality IS NOT NULL AND f.quality != '[]'",
                 "flagged": "f.hold='review'", "noorg": "f.hold='skip'", "discarded": "f.gone='discard'",
                 "trashed": "f.gone IN ('trash','deleted')"}.get(filter, "1")
        args: list = [job]
        if q.strip():
            where += " AND (f.path LIKE ? OR p.artist LIKE ? OR p.title LIKE ? OR p.album LIKE ? OR t.artist LIKE ?)"
            args += [f"%{q.strip()}%"] * 5
        c = conn(request)
        try:
            base = f"""FROM files f LEFT JOIN tags_original t ON t.file_id=f.id
                       LEFT JOIN proposals p ON p.file_id=f.id WHERE f.job_id=? AND {where}"""
            count = c.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
            rows = [dict(x) for x in c.execute(
                f"""SELECT f.id, f.path, f.ext, f.duration, f.error, f.size, f.bitrate, f.samplerate, f.bits,
                      f.channels, f.quality, f.cutoff, f.hold, f.hold_note, f.gone, t.artist t_artist, t.title t_title, t.album t_album, t.date t_date, t.tracknumber t_track,
                      p.* {base} ORDER BY f.path LIMIT ? OFFSET ?""",
                (*args, PAGE, (max(page, 1) - 1) * PAGE))]
        finally:
            c.close()
        job_d = job_or_404(request, job)
        dirs = organize.DirCache()
        parents = {str(Path(x["path"]).parent) for x in rows}
        with ThreadPoolExecutor(8) as ex:  # no NAS listar pasta por pasta em fila seria lento
            list(ex.map(dirs.files, parents))
        for x in rows:
            p = Path(x["path"])
            names = dirs.files(str(p.parent))
            x["has_lrc"] = any(os.path.normcase(p.stem + e) in names for e in organize.LYRIC_EXTS)
        return render(request, "review.html", {
            "rows": rows, "job_id": job, "nav_job": job, "job": job_d, "filter": filter, "q": q, "count": count,
            "page": page, "pages": max(1, -(-count // PAGE)), "stats": stats(request, job),
            "est": estimates(request, job), "msg": msg})

    @app.post("/review/{job_id}/reanalyze")
    def reanalyze(request: Request, job_id: int):
        if busy_with(request, job_id):
            return RedirectResponse(f"/review?job={job_id}&msg=busy", status_code=303)
        c = conn(request)
        try:
            look = lambda: {r["file_id"]: tuple(r) for r in c.execute(
                "SELECT p.file_id, p.title, p.artist, p.album, p.albumartist, p.date, p.tracknumber, p.discnumber, "
                "p.genre, p.dup_of, p.issues FROM proposals p JOIN files f ON f.id=p.file_id WHERE f.job_id=?",
                (job_id,))}
            before = look()
            analyze.analyze_job(c, job_id)
            after = look()
        finally:
            c.close()
        n = sum(after[k] != before.get(k) for k in after)
        return RedirectResponse(f"/review?job={job_id}&msg={n}", status_code=303)

    @app.post("/review/{job_id}/identify")
    def identify(request: Request, job_id: int, scope: str = Form("issues"), fast: str = Form("")):
        jid = runner(request).start_identify(job_id, scope=scope, fast=bool(fast))
        return RedirectResponse(f"/jobs/{jid}", status_code=303)

    @app.post("/review/{job_id}/confirm")
    def confirm(request: Request, job_id: int):
        return RedirectResponse(f"/jobs/{runner(request).start_confirm(job_id)}", status_code=303)

    @app.post("/review/{job_id}/run/{kind}")
    def run_extra(request: Request, job_id: int, kind: str, all: str = Form("")):
        if kind not in EXTRA_KINDS:
            raise HTTPException(404)
        if kind == "fingerprint" and not online.KEYS.get("acoustid_key"):
            raise HTTPException(400, tr("Cadastre sua chave do AcoustID em Configurações → Fontes de dados"))
        jid = runner(request).start_simple(kind, job_id, all=bool(all))
        return RedirectResponse(f"/jobs/{jid}", status_code=303)

    @app.post("/review/{job_id}/hold")
    async def hold_files(request: Request, job_id: int):
        """Marca músicas (presa ao arquivo): review = Para revisar, skip = Não organizar, clear = tira a marca."""
        f = await request.form()
        ids = [int(x) for x in f.getlist("ids") if str(x).isdigit()]
        mark = str(f.get("hold") or "")
        if mark not in ("review", "skip", "clear"):
            raise HTTPException(400, tr("Marca inválida"))
        note = str(f.get("note") or "").strip()[:200] or None
        if ids:
            c = conn(request)
            try:
                with c:
                    c.executemany("UPDATE files SET hold=?, hold_note=? WHERE id=? AND job_id=?",
                                  [(None if mark == "clear" else mark, None if mark == "clear" else note, i, job_id)
                                   for i in ids])
            finally:
                c.close()
        back = str(f.get("back") or f"/review?job={job_id}")
        return RedirectResponse(back if back.startswith("/review") else f"/review?job={job_id}", status_code=303)

    # ---------- descartar / apagar / trazer de volta ----------
    def _ids_of(f) -> list[int]:
        return [int(x) for x in f.getlist("ids") if str(x).isdigit()]

    def _live_files(request: Request, job_id: int, ids: list[int]) -> list[dict]:
        """Músicas da análise que ainda estão no lugar (não descartadas/apagadas)."""
        if not ids:
            return []
        c = conn(request)
        try:
            q = ",".join("?" * len(ids))
            return [dict(r) for r in c.execute(
                f"SELECT id, path FROM files WHERE job_id=? AND COALESCE(gone,'')='' AND id IN ({q})", (job_id, *ids))]
        finally:
            c.close()

    def _protected(request: Request) -> list[Path]:
        """Pastas que descarte/lixeira não podem ser, conter nem ficar dentro: biblioteca, pasta vigiada e
        pastas de qualquer análise."""
        s = prefs(request)
        out = [Path(v) for k in ("auto_watch", "auto_dest", "default_dest") if (v := str(s.get(k) or "").strip())]
        if str(s.get("auto_watch") or "").strip():  # _Revisar e _Substituídas guardam músicas: esvaziar não pode apagar
            hold = auto.hold_root(s, Path(s["auto_watch"]))
            out += [hold / n for k in ("review", "replaced") for n in set(scanner.SPECIAL[k].values())]
        c = conn(request)
        try:
            for roots, kind, params in c.execute("SELECT roots, kind, params FROM jobs WHERE kind IN ('scan','organize')"):
                if kind == "organize" and json.loads(params or "{}").get("move_to"):
                    continue  # mover para descarte/lixeira/_Revisar: o destino é justamente essa pasta
                out += [Path(r) for r in json.loads(roots or "[]")]
        finally:
            c.close()
        return out

    def _has_live_files(request: Request, folder: str) -> bool:
        """Há música da biblioteca (ainda no lugar, segundo o banco) dentro da pasta? Cobre histórico apagado."""
        p = str(discard._norm(Path(folder))).rstrip("\\/") + os.sep
        like = p.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        c = conn(request)
        try:
            return c.execute("SELECT 1 FROM files WHERE COALESCE(gone,'')='' AND path LIKE ? ESCAPE '\\' LIMIT 1",
                             (like,)).fetchone() is not None
        finally:
            c.close()

    def _folder_error(request: Request, key: str, folder: str, pending: dict | None = None) -> str | None:
        """Mensagem se a pasta de descarte/lixeira escolhida é perigosa (ver discard.folder_problem)."""
        s = {**prefs(request), **(pending or {})}
        other = "trash_dir" if key == "discard_dir" else "discard_dir"
        others = [Path(s[other])] if str(s.get(other) or "").strip() else []
        why = discard.folder_problem(Path(folder), _protected(request), others)
        if not why and Path(folder).exists() and _has_live_files(request, folder):
            why = "Essa pasta tem músicas da biblioteca (segundo o histórico de análises)"
        return tr(why) if why else None

    def _need_folder(request: Request, job_id: int, key: str):
        """Pasta de descarte/lixeira ainda não definida: 409 com sugestão (a tela abre a janela de escolha)."""
        folder = str(prefs(request).get(key) or "").strip()
        if folder:
            return folder, None
        roots = runner(request)._scan_roots(job_id)
        base = roots[0] if roots else Path.home()
        name = scanner.special_name("discard" if key == "discard_dir" else "trash", base)
        return "", JSONResponse({"need": key, "suggest": str(base / name)}, 409)

    def _back(f, job_id: int, extra: str = "") -> RedirectResponse:
        back = str(f.get("back") or f"/review?job={job_id}")
        if not back.startswith("/review"):
            back = f"/review?job={job_id}"
        if extra:
            back += ("&" if "?" in back else "?") + extra
        return RedirectResponse(back, status_code=303)

    def _move_gone(request: Request, job_id: int, ids: list[int], key: str, gone: str, f):
        folder, need = _need_folder(request, job_id, key)
        if need:
            return need
        if not config.allowed(Path(folder)):
            raise HTTPException(400, tr("Pasta fora das pastas permitidas"))
        why = _folder_error(request, key, folder)
        if why:
            raise HTTPException(400, why)
        if key == "trash_dir":
            try:
                if not (Path(folder) / discard.MARKER).exists():
                    discard.mark_trash(Path(folder))
            except OSError:
                pass
        jid = runner(request).start_move_to(job_id, set(ids), folder, gone=gone)
        if jid is None:
            return _back(f, job_id, "msg=nothing")
        return RedirectResponse(f"/jobs/{jid}", status_code=303)

    @app.post("/review/{job_id}/discard")
    async def discard_files(request: Request, job_id: int):
        f = await request.form()
        ids = [r["id"] for r in _live_files(request, job_id, _ids_of(f))]
        if not ids:
            return _back(f, job_id, "msg=nothing")
        return _move_gone(request, job_id, ids, "discard_dir", "discard", f)

    @app.post("/review/{job_id}/delete")
    async def delete_files(request: Request, job_id: int):
        f = await request.form()
        rows = _live_files(request, job_id, _ids_of(f))
        if not rows:
            return _back(f, job_id, "msg=nothing")
        forever = str(f.get("forever") or "") == "1"
        local = [] if forever else [r for r in rows if discard.use_recycle(Path(r["path"]))]
        net = [] if forever else [r for r in rows if r not in local]
        if net and not str(prefs(request).get("trash_dir") or "").strip():
            return _need_folder(request, job_id, "trash_dir")[1]
        if net:  # a pasta da lixeira tem de servir ANTES de mandar o resto para a Lixeira do Windows
            tdir = str(prefs(request).get("trash_dir") or "").strip()
            if not config.allowed(Path(tdir)):
                raise HTTPException(400, tr("Pasta fora das pastas permitidas"))
            why = _folder_error(request, "trash_dir", tdir)
            if why:
                raise HTTPException(400, why)
        gone_ids, errors = [], 0
        if forever or local:
            todo = rows if forever else local
            paths = [Path(r["path"]) for r in todo]
            if forever:
                res = discard.delete_forever(paths)
            else:  # a música e a letra dela vão juntas para a Lixeira do Windows
                res = discard.recycle([x for p in paths for x in (p, *discard.sidecars(p))])
            bad = {os.path.normcase(str(p)) for p, err in res if err}
            for r in todo:
                if os.path.normcase(str(Path(r["path"]))) in bad:
                    errors += 1
                else:
                    gone_ids.append(r["id"])
        if gone_ids:
            c = conn(request)
            try:
                with c:
                    c.executemany("UPDATE files SET gone='deleted', gone_job=NULL WHERE id=?", [(i,) for i in gone_ids])
            finally:
                c.close()
        if net:
            return _move_gone(request, job_id, [r["id"] for r in net], "trash_dir", "trash", f)
        return _back(f, job_id, f"msg=deleted-{len(gone_ids)}" + (f"-err{errors}" if errors else ""))

    @app.post("/review/{job_id}/restore")
    async def restore_files(request: Request, job_id: int):
        """Traz de volta (desfaz só o mover dessas músicas). Só descartadas/apagadas na pasta de lixeira."""
        f = await request.form()
        ids = _ids_of(f)
        by_job: dict[int, set[int]] = {}
        if ids:
            c = conn(request)
            try:
                q = ",".join("?" * len(ids))
                for r in c.execute(f"SELECT id, gone_job FROM files WHERE job_id=? AND gone IN ('discard','trash') "
                                   f"AND gone_job IS NOT NULL AND id IN ({q})", (job_id, *ids)):
                    by_job.setdefault(r["gone_job"], set()).add(r["id"])
            finally:
                c.close()
        last = None
        for gj, fids in by_job.items():
            last = runner(request).start_restore(gj, fids) or last
        if last is None:
            return _back(f, job_id, "msg=nothing")
        return RedirectResponse(f"/jobs/{last}", status_code=303)

    @app.post("/settings/folders")
    async def settings_folders(request: Request):
        f = await request.form()
        vals = {}
        for k in ("discard_dir", "trash_dir"):
            v = str(f.get(k) or "").strip().strip('"')
            if not v:
                continue
            if not config.allowed(Path(v)):
                return JSONResponse({"error": tr("Pasta fora das pastas permitidas")}, 400)
            why = _folder_error(request, k, v, {kk: vv for kk, vv in vals.items() if kk != k})
            if why:
                return JSONResponse({"error": why}, 400)
            vals[k] = v
        for k, v in vals.items():
            try:
                if k == "trash_dir":
                    discard.mark_trash(Path(v))
                else:
                    Path(v).mkdir(parents=True, exist_ok=True)
            except OSError as e:
                return JSONResponse({"error": tr("Não foi possível criar a pasta") + f": {e}"}, 400)
        if vals:
            settings.save(request.app.state.data_dir, vals)
        return {"ok": True, **vals}

    @app.get("/settings/trash")
    def trash_info(request: Request):
        d = str(prefs(request).get("trash_dir") or "").strip()
        n, size = discard.trash_usage(Path(d)) if d and Path(d).is_dir() else (0, 0)
        return {"files": n, "bytes": size, "dir": d}

    @app.post("/settings/trash/empty")
    async def trash_empty(request: Request):
        f = await request.form()
        d = str(prefs(request).get("trash_dir") or "").strip()
        if str(f.get("confirm") or "") != "1" or not d:
            raise HTTPException(400, tr("Confirme para esvaziar a lixeira"))
        if not config.allowed(Path(d)):
            raise HTTPException(400, tr("Pasta fora das pastas permitidas"))
        s = prefs(request)
        others = [Path(s["discard_dir"])] if str(s.get("discard_dir") or "").strip() else []
        if _has_live_files(request, d):
            raise HTTPException(400, tr("Essa pasta tem músicas da biblioteca (segundo o histórico de análises)"))
        try:
            n = discard.empty_trash(Path(d), _protected(request), others)
        except ValueError as e:
            raise HTTPException(400, tr(str(e)))
        c = conn(request)
        try:  # o que estava na lixeira e não existe mais deixa de ter "trazer de volta"
            with c:
                for r in c.execute("SELECT f.id, o.dst FROM files f JOIN operations o ON o.job_id=f.gone_job "
                                   "AND o.file_id=f.id WHERE f.gone='trash'").fetchall():
                    if not os.path.exists(r["dst"]):
                        c.execute("UPDATE files SET gone='deleted', gone_job=NULL WHERE id=?", (r["id"],))
        finally:
            c.close()
        return {"removed": n}

    @app.post("/review/{job_id}/fresh")
    async def fresh_files(request: Request, job_id: int):
        """Limpar e buscar de novo: identifica do zero (som + online pelo nome), sem mexer no arquivo."""
        f = await request.form()
        ids = {r["id"] for r in _live_files(request, job_id, _ids_of(f))}
        if not ids:
            return _back(f, job_id)
        if busy_with(request, job_id):
            return RedirectResponse(f"/review?job={job_id}&msg=busy", status_code=303)
        return RedirectResponse(f"/jobs/{runner(request).start_fresh(job_id, ids)}", status_code=303)

    @app.post("/review/{job_id}/bulk")
    async def bulk_edit(request: Request, job_id: int):
        """Edição em lote: aplica os campos preenchidos às músicas marcadas."""
        f = await request.form()
        ids = [int(x) for x in f.getlist("ids") if str(x).isdigit()]
        vals = {k: str(f.get(k) or "").strip() for k in BULK_KEYS if str(f.get(k) or "").strip()}
        if ids and vals:
            c = conn(request)
            try:
                with c:
                    c.executemany(
                        f"UPDATE proposals SET {', '.join(f'{k}=?' for k in vals)}, edited=1, confidence=100, "
                        "issues='[\"Editado por você (em lote)\"]', dup_of=NULL WHERE file_id=? AND file_id IN "
                        "(SELECT id FROM files WHERE job_id=?)", [(*vals.values(), i, job_id) for i in ids])
            finally:
                c.close()
        back = str(f.get("back") or f"/review?job={job_id}")
        return RedirectResponse(back if back.startswith("/review") else f"/review?job={job_id}", status_code=303)

    @app.get("/albums", response_class=HTMLResponse)
    def albums_page(request: Request, job: int | None = None, show: str = "incomplete"):
        job = job or latest_scan(request)
        if not job:
            return RedirectResponse("/", status_code=303)
        where = {"incomplete": "matched > 0 AND matched < nb_tracks", "found": "matched > 0",
                 "notfound": "matched = 0"}.get(show, "1")
        c = conn(request)
        try:
            rows = [dict(r) for r in c.execute(
                f"SELECT * FROM albums WHERE job_id=? AND {where} ORDER BY artist COLLATE NOCASE, title COLLATE NOCASE",
                (job,))]
        finally:
            c.close()
        for r in rows:
            r["missing_l"] = json.loads(r["missing"] or "[]")
        return render(request, "albums.html", {"rows": rows, "job_id": job, "nav_job": job, "show": show,
                                               "stats": stats(request, job)})

    @app.post("/review/{job_id}/covers")
    def find_covers(request: Request, job_id: int):
        return RedirectResponse(f"/jobs/{runner(request).start_covers(job_id)}", status_code=303)

    @app.get("/files/{file_id}/row", response_class=HTMLResponse)
    def file_row(request: Request, file_id: int):
        return templates.TemplateResponse(request, "_row.html", row_ctx(request, file_id))

    @app.get("/files/{file_id}/edit", response_class=HTMLResponse)
    def file_edit(request: Request, file_id: int):
        return templates.TemplateResponse(request, "_edit.html", row_ctx(request, file_id))

    @app.post("/files/{file_id}", response_class=HTMLResponse)
    async def file_save(request: Request, file_id: int):
        form = await request.form()
        keys = TAG_KEYS + tuple(k for k in EXTRA_KEYS if k in form)
        vals = [(str(form.get(k) or "").strip() or None) for k in keys]
        c = conn(request)
        try:
            with c:
                c.execute(f"UPDATE proposals SET {', '.join(f'{k}=?' for k in keys)}, edited=1, "
                          "confidence=100, issues='[\"Editado por você\"]', dup_of=NULL WHERE file_id=?",
                          (*vals, file_id))
        finally:
            c.close()
        return templates.TemplateResponse(request, "_row.html", row_ctx(request, file_id))

    @app.post("/files/{file_id}/revert", response_class=HTMLResponse)
    def file_revert(request: Request, file_id: int):
        c = conn(request)
        try:
            job = c.execute("SELECT job_id FROM files WHERE id=?", (file_id,)).fetchone()[0]
            with c:
                # volta ao que a análise local propõe: não sobra nada do que foi digitado
                c.execute("UPDATE proposals SET edited=0, source='local', album_fix=NULL, online_status=NULL, "
                          "online_job=NULL, issues='[]' WHERE file_id=?", (file_id,))
            analyze.analyze_job(c, job)
        finally:
            c.close()
        return templates.TemplateResponse(request, "_row.html", row_ctx(request, file_id))

    @app.get("/files/{file_id}/cover")
    def file_cover(request: Request, file_id: int):
        """Miniatura: a capa que está dentro do arquivo, ou a imagem da pasta escolhida como capa."""
        r = row_ctx(request, file_id)["r"]
        data = covers.embedded(Path(r["path"]))
        if not data and (r["cover"] or "").startswith("file:"):
            try:
                data = covers.fetch(r["cover"])
            except (OSError, ValueError):
                data = None
        if not data:
            raise HTTPException(404)
        return Response(data, media_type=covers._mime(data), headers={"Cache-Control": "private, max-age=60"})

    @app.get("/files/{file_id}/audio")
    def file_audio(request: Request, file_id: int):
        r = row_ctx(request, file_id)["r"]
        if not Path(r["path"]).is_file():
            raise HTTPException(404)
        mime = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".flac": "audio/flac", ".ogg": "audio/ogg",
                ".wav": "audio/wav", ".opus": "audio/ogg"}.get((r["ext"] or "").lower(), "application/octet-stream")
        return FileResponse(r["path"], media_type=mime)

    @app.get("/files/{file_id}/online", response_class=HTMLResponse)
    @app.get("/files/{file_id}/deezer", response_class=HTMLResponse)
    def file_online(request: Request, file_id: int, q: str = ""):
        ctx = row_ctx(request, file_id)
        r = ctx["r"]
        # campos editados na tela (ainda não salvos) valem para a busca e a comparação
        for k in ("artist", "title", "album", "albumartist", "date", "tracknumber", "discnumber", "genre"):
            if k in request.query_params:
                r[k] = request.query_params[k].strip() or None
        q = q.strip() or f"{analyze.primary_artist(r.get('artist')) or ''} {r.get('title') or ''}".strip()
        ctx["results"], ctx["errors"] = online.search_all(q, r.get("duration"), r) if q else ([], [])
        withp = [t for t in ctx["results"] if t.get("preview")][:10]
        song = runner(request)._song({"file_id": file_id, "path": r["path"]}) if withp else None
        if song:
            with ThreadPoolExecutor(5) as ex:
                for t, clip in zip(withp, ex.map(lambda t: sound.preview(t["preview"]), withp)):
                    t["sound_d"] = sound.distance(song, clip)
        ctx["sound_limit"] = sound.LIMIT
        ctx["q"], ctx["sources"], ctx["active"] = q, online.SOURCES, online.active_sources()
        return templates.TemplateResponse(request, "_online.html", ctx)

    @app.post("/files/{file_id}/online/{source}/{item_id}", response_class=HTMLResponse)
    def file_online_apply(request: Request, file_id: int, source: str, item_id: str, agree: str = Form("")):
        c = conn(request)
        try:
            who = lambda: tuple(analyze.key(x) for x in c.execute(
                "SELECT title, artist FROM proposals WHERE file_id=?", (file_id,)).fetchone())
            before = who()
            online.apply_details(c, file_id, online.details(source, item_id), source=source,
                                 agree=[a for a in agree.split(",") if a])
            with c:
                c.execute("UPDATE proposals SET edited=1, dup_of=NULL WHERE file_id=?", (file_id,))
                if who() != before:  # a letra guardada era de outra música
                    c.execute("UPDATE proposals SET lyrics=NULL, lyrics_status=NULL WHERE file_id=?", (file_id,))
                need = c.execute("SELECT lyrics IS NULL FROM proposals WHERE file_id=?", (file_id,)).fetchone()[0]
            if need:
                runner(request).lyrics_for(file_id)
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(502, tr(f"Falha ao buscar detalhes ({type(e).__name__})"))
        finally:
            c.close()
        return templates.TemplateResponse(request, "_row.html", {**row_ctx(request, file_id), "reload_row": bool(need)})

    @app.post("/files/{file_id}/deezer/{track_id}", response_class=HTMLResponse)
    def file_deezer_apply(request: Request, file_id: int, track_id: int):
        return file_online_apply(request, file_id, "deezer", str(track_id), "")

    # ---------- organizar ----------
    @app.get("/organize", response_class=HTMLResponse)
    def organize_page(request: Request, job: int | None = None, dest: str = "", pattern: str = "",
                      mode: str = "", write_tags: str = "", skip_dups: str = "", images: str = "",
                      lyrics: str = "", preview: str = "", include_unsure: str = ""):
        job = job or latest_scan(request)
        if not job:
            return RedirectResponse("/", status_code=303)
        s = prefs(request)
        if not preview:  # primeira vez na tela: usa as configurações
            dest, images, lyrics = dest or s["default_dest"], s["extras_images"], s["extras_lyrics"]
        ctx = {"job_id": job, "nav_job": job, "dest": dest, "pattern": pattern or s["default_pattern"],
               "mode": mode or s["default_mode"], "images": bool(images), "lyrics": bool(lyrics),
               "include_unsure": bool(include_unsure), "write_tags": bool(write_tags) or not preview, "skip_dups": bool(skip_dups) or not preview,
               "stats": stats(request, job), "plan": None, "error": None}
        pattern, mode = ctx["pattern"], ctx["mode"]
        roots = job_or_404(request, job)["roots_l"]
        if mode == "inplace":  # reorganiza dentro da própria pasta de origem
            if len(roots) != 1:
                ctx["error"] = "Reorganizar no lugar funciona quando a análise tem uma pasta de origem só."
                preview = ""
            else:
                c = conn(request)
                try:
                    dest = ctx["dest"] = organize.inplace_root(c, job, roots[0], pattern)
                finally:
                    c.close()
        if preview:
            if not dest.strip():
                ctx["error"] = "Escolha a pasta de destino."
            elif not config.allowed(Path(dest.strip().strip('"'))):
                ctx["error"] = "Pasta de destino fora das pastas permitidas"
            else:
                srcs = [Path(r) for r in roots]
                d = Path(dest.strip().strip('"'))
                own = bool(s["setup_base"]) and str(d) == s["default_dest"] and d not in srcs  # fora das análises
                if any(d == r or r in d.parents for r in srcs) and mode == "copy" and not own:
                    ctx["error"] = "O destino não pode ficar dentro da pasta de origem ao copiar."
                else:
                    c = conn(request)
                    try:
                        plan = organize.build_plan(c, job, str(d), pattern, ctx["skip_dups"],
                                                   ctx["images"], ctx["lyrics"], "copy" if mode == "copy" else "move",
                                                   ctx["include_unsure"])
                    finally:
                        c.close()
                    tree: dict = {}
                    for p in plan:
                        if p.get("dst"):
                            rel = Path(p["dst"]).relative_to(d) if p["dst"].startswith(str(d)) else Path(p["dst"])
                            tree.setdefault(str(rel.parent), []).append(rel.name)
                    songs = [p for p in plan if not p.get("kind")]
                    c = conn(request)
                    try:
                        ctx["t_est"] = sum(p["status"] in ("ok", "warn") for p in plan) * estimate.per_item(
                            c, "organize", {"mode": "copy" if mode == "copy" else "move"}, organize.is_remote(d))
                    finally:
                        c.close()
                    ctx.update(plan=songs, tree=[(k, sorted(v)) for k, v in sorted(tree.items())[:400]],
                               n_dirs=len(tree), dest=str(d), n_same=sum(1 for p in songs if p.get("same")),
                               n_review=sum(1 for p in songs if p.get("review")),
                               counts={k: sum(1 for p in songs if p["status"] == k) for k in ("ok", "warn", "skip")},
                               n_images=sum(1 for p in plan if p.get("kind") == "image"),
                               n_lyrics=sum(1 for p in plan if p.get("kind") == "lyrics"))
        return render(request, "organize.html", ctx)

    @app.post("/organize")
    def organize_run(request: Request, job: int = Form(...), dest: str = Form(""), pattern: str = Form(...),
                     mode: str = Form("copy"), write_tags: str = Form(""), skip_dups: str = Form(""),
                     images: str = Form(""), lyrics: str = Form(""), include_unsure: str = Form("")):
        if mode == "inplace":
            roots = job_or_404(request, job)["roots_l"]
            if len(roots) != 1:
                raise HTTPException(400, tr("Reorganizar no lugar precisa de uma pasta de origem só"))
            c = conn(request)
            try:
                dest, mode = organize.inplace_root(c, job, roots[0], pattern), "move"
            finally:
                c.close()
        if not dest.strip():
            raise HTTPException(400, tr("Escolha a pasta de destino"))
        d = Path(dest.strip().strip('"'))
        if not config.allowed(d):
            raise HTTPException(400, tr("Pasta de destino fora das pastas permitidas"))
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise HTTPException(400, tr(f"Não foi possível criar a pasta de destino: {e}"))
        jid = runner(request).start_organize(job, str(d), pattern, "move" if mode == "move" else "copy",
                                             bool(write_tags), bool(skip_dups), bool(images), bool(lyrics),
                                             bool(include_unsure))
        return RedirectResponse(f"/jobs/{jid}", status_code=303)

    return app


app = create_app()
