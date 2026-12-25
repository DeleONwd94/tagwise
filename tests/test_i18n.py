"""Idiomas: nada pode faltar em inglês ou espanhol, e o português de dentro não muda."""
import ast
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jinja2 import Environment

from mlo import analyze, i18n, online, organize
from mlo.web import FIELDS_PT, KIND_PT, STATUS_PT, create_app
from mlo.tags import EXTRA_PT
from tests.conftest import make_wav

MLO = Path(i18n.__file__).parent
TEMPLATES = sorted((MLO / "templates").glob("*.html"))
# iguais em todos os idiomas (nomes próprios e termos técnicos)
SAME = {"Tagwise", "Tagwise{0}", "Tagwise v{0}", "Discogs", "Last.fm", "API key", "album, ep, single…", "Singles", "ISRC ",
        "{{ status_pt(s) }}", "Tagwise {0}"}


@pytest.fixture
def lang():
    yield i18n.set_lang
    i18n.set_lang("pt")


def _missing(code):
    cat, out = i18n.catalog(code)["html"], []

    def find(kind, s):
        if s in cat:
            return cat[s]
        plain = re.sub(r"\{\{.*?\}\}|\{%.*?%\}|\{\d+\}", "", s)
        if s in SAME or not i18n.WORD.search(plain):
            return None
        if kind == "lit" and not (" " in s.strip() and re.search(r"[A-Za-z]{3}", s) or s[:1].isupper() or
                                  re.search("[à-ÿ]", s)):
            return None  # 'all', 'b-ok'...: códigos, não textos
        if kind == "lit" and re.match(r"^b-|^on$", s):
            return None
        out.append((kind, s))
        return None
    for p in TEMPLATES:
        i18n.translate_source(p.read_text(encoding="utf-8"), find)
    return out


@pytest.mark.parametrize("code", ["en", "es"])
def test_every_screen_text_is_translated(code):
    assert _missing(code) == []


@pytest.mark.parametrize("p", TEMPLATES, ids=lambda p: p.name)
def test_templates(p):
    src = p.read_text(encoding="utf-8")
    assert i18n.translate_source(src, lambda k, s: None) == src  # sem tradução: idêntico
    for code in ("en", "es"):
        Environment().parse(i18n.translate_source(src, i18n.finder(code)))  # continua um template válido


def test_rows_are_complete_and_keep_placeholders():
    sec = None
    for n, line in enumerate((MLO / "locales" / "strings.tsv").read_text(encoding="utf-8").splitlines(), 1):
        if line.startswith("["):
            sec = line
            continue
        if not sec or not line:
            continue
        cols = line.split("\t")
        assert len(cols) == 3 and all(cols), f"linha {n}: {line[:60]}"
        for c in cols[1:]:
            assert sorted(re.findall(r"\{\d+\}|\{\{.*?\}\}", c)) == sorted(re.findall(r"\{\d+\}|\{\{.*?\}\}", cols[0])), f"linha {n}"
            if sec == "[html]":
                assert '"' not in c and "'" not in c, f"linha {n}: aspas retas quebram o HTML"


def _py_messages():
    """Textos de aviso que o Python monta e mostra: issues.append(...), JSON de erro, message=..."""
    out = set()
    for name in ("analyze", "albums", "quality", "online", "jobs", "organize", "covers", "web", "quicksetup"):
        tree = ast.parse((MLO / f"{name}.py").read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            vals = []
            if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "append" and \
                    getattr(n.func.value, "id", "") in ("issues", "iss"):
                vals = n.args
            elif isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) in (
                    "SearchError", "SetupError", "tr", "HTTPException"):
                vals = n.args
            elif isinstance(n, ast.keyword) and n.arg in ("message", "note"):
                vals = [n.value]
            for v in vals:
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    out.add(v.value)
                elif isinstance(v, ast.JoinedStr):
                    out.add("".join(x.value if isinstance(x, ast.Constant) else "7" for x in v.values))
    return {s for s in out if re.search("[A-Za-zÀ-ÿ]{3}", s)}


@pytest.mark.parametrize("code", ["en", "es"])
def test_python_messages_are_translated(code):
    cat = i18n.catalog(code)["msg"]

    def known(s):
        s = s[:1].upper() + s[1:] if s[:1].upper() + s[1:] in cat else s
        return s in cat or any(rx.match(s) for rx, _ in i18n._patterns(code))
    bad = [s for s in _py_messages() for part in s.split(" · ") if not known(part) and not re.fullmatch(r"7(: 7)?", part)]
    # montadas em pedaços no jobs.py; conferidas em test_real_messages
    bad = [s for s in bad if not s.startswith(("Letras: 7 7", "Som e qualidade"))]
    assert bad == []
    for d in (STATUS_PT, KIND_PT, FIELDS_PT, {k: v[0] for k, v in organize.PATTERNS.items()},
              {k: v for k, v in EXTRA_PT.items() if v != "ISRC"}):
        assert all(v in cat for v in d.values())


@pytest.mark.parametrize("code", ["en", "es"])
def test_js_texts_are_translated(code):
    src = (MLO / "static" / "app.js").read_text(encoding="utf-8") + \
        (MLO / "templates" / "settings.html").read_text(encoding="utf-8")
    used = set(re.findall(r'(?<![\w.])T\("((?:[^"\\]|\\.)*)"', src))
    assert len(used) > 25 and used == set(i18n.catalog(code)["js"])


REAL = {
    "Letras: 26 novas · 0 já tinham · 124 não existem no LRCLIB. O .lrc é criado ao organizar (com “Levar letras”).":
        "Lyrics: 26 new · 0 already had them · 124 not on LRCLIB. The .lrc is created when organizing (with “Include lyrics”).",
    "Letras: 1 nova · 2 já tinham · 3 não existem no LRCLIB nem no Vagalume · 4 não puderam ser pesquisadas. "
    "O .lrc é criado ao organizar (com “Levar letras”).":
        "Lyrics: 1 new · 2 already had them · 3 not on LRCLIB or Vagalume · 4 could not be searched. "
        "The .lrc is created when organizing (with “Include lyrics”).",
    "7 de 8 músicas encontradas online · 1 não encontradas": "7 of 8 songs found online · 1 not found",
    "Som e qualidade lidos em 8 músicas · 0 com alerta de qualidade. A pesquisa online agora confere pelo som.":
        "Sound and quality read for 8 songs · 0 with quality alerts. The online search now checks by sound.",
    "Online diz: ano 2014, faixa 3": "Online says: year 2014, track 3",
    "Confirmado em 2 fontes (Deezer + iTunes)": "Confirmed by 2 sources (Deezer + iTunes)",
    "Nome bate, som não confirma: Zé – Início (Ao Vivo) (Deezer)": "Name matches, sound does not: Zé – Início (Ao Vivo) (Deezer)",
    "Texto que o app não conhece": "Texto que o app não conhece",
}


def test_real_messages(lang):
    lang("en")
    for pt, en in REAL.items():
        assert i18n.tr(pt) == en
    lang("pt")
    assert all(i18n.tr(k) == k for k in REAL)


def test_unknown_language_follows_windows(lang, monkeypatch):
    monkeypatch.setattr(i18n, "system_lang", lambda: "es")
    lang("xx")
    assert i18n.lang() == "es"
    lang("")
    assert i18n.lang() == "es"


@pytest.fixture
def app(tmp_path, monkeypatch, lang):
    from mlo.jobs import JobRunner
    monkeypatch.setattr(JobRunner, "_auto_sound", lambda self, j: None)
    make_wav(tmp_path / "m" / "Zé - Disco" / "01 - Início - Zé.wav", 1)
    make_wav(tmp_path / "m" / "Zé - Disco" / "02 - Capa - Zé.wav", 2)
    with TestClient(create_app(tmp_path / "data")) as c:
        c.r = c.app.state.runner
        c.sc = c.r.start_scan([tmp_path / "m"])
        c.r.wait(c.sc, 20)
        yield c


PT_LEFT = re.compile(r"\b(não|você|músicas?|pasta|arquivos?|são|faixas?|letras|salvar|configurações|revisão)\b", re.I)


@pytest.mark.parametrize("code,word", [("en", "Settings"), ("es", "Configuración"), ("pt", "Configurações")])
def test_change_language_in_settings(app, code, word):
    r = app.post("/settings", data={"language": code, "clean_start": "1"})
    assert word in r.text and f'<option value="{code}" selected' in r.text
    for url in ("/", f"/review?job={app.sc}", f"/albums?job={app.sc}", f"/jobs/{app.sc}", "/settings",
                f"/organize?job={app.sc}", "/files/1/edit",
                f"/organize?job={app.sc}&preview=1&dest=C%3A%5Cx%5Cy&pattern=artist_album&mode=copy"):
        page = app.get(url)
        assert page.status_code == 200, url
        if code == "en":
            text = re.sub(r"<script.*?</script>|<[^>]+>", " ", page.text, flags=re.S)
            assert not PT_LEFT.search(text), (url, PT_LEFT.search(text), text[max(0, PT_LEFT.search(text).start() - 60):][:140])
    rev = app.get(f"/review?job={app.sc}").text
    assert "Início" in rev and "Capa" in rev  # nomes das músicas não são traduzidos
    app.post("/settings", data={"clean_start": "1"})  # salvar sem o campo não muda o idioma
    assert i18n.lang() == code


def test_database_stays_in_portuguese(app):
    app.post("/settings", data={"language": "en"})
    app.post(f"/review/{app.sc}/reanalyze")
    import sqlite3
    c = sqlite3.connect(app.app.state.db_path)
    iss = c.execute("SELECT issues FROM proposals").fetchone()[0]
    c.close()
    assert "Sem artista na tag" in iss or "Sem título" in iss
    assert "No artist in the tags" in app.get(f"/review?job={app.sc}").text


def test_folder_names_follow_language(lang):
    p = {"title": None, "artist": None, "album": "X", "albumartist": None}
    lang("en")
    assert organize.dest_for(p, "artist_album").startswith("Unknown Artist/X")
    lang("pt")
    assert organize.dest_for(p, "artist_album").startswith("Artista desconhecido/X")
    assert analyze.as_artist("Various Artists") is None and analyze.as_artist("Varios Artistas") is None


def test_itunes_without_store_falls_back(monkeypatch):
    seen = []

    class R:
        def __init__(self, code):
            self.status_code = code

        def raise_for_status(self):
            assert self.status_code == 200

        def json(self):
            return {"results": []}

    class C:
        def get(self, url, params=None, **k):
            seen.append(params["country"])
            return R(200 if params["country"] == "US" else 400)
    monkeypatch.setattr(online, "client", lambda: C())
    monkeypatch.setattr(online, "ITUNES_RATE", online.Rate(1000))
    assert online.itunes_get("search", {"term": "x", "country": "KP"}) == {"results": []}
    assert seen == ["KP", "US"]
