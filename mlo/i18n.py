"""Idiomas da interface: português (original), inglês e espanhol.

O português é a língua de dentro do app: avisos e mensagens são guardados em português no banco, e vários
filtros dependem deles. A tradução acontece só na hora de mostrar:
- telas: o texto dos templates é trocado quando o template é carregado (TranslatingLoader);
- mensagens montadas no Python (avisos, resultados de tarefas): tr(), que entende os trechos variáveis;
- JavaScript: função T(), com o dicionário enviado pela página.
Os textos ficam em mlo/locales/strings.tsv (os três idiomas lado a lado). tests/test_i18n.py avisa quando falta alguma tradução.
"""
import os
import re
from functools import lru_cache
from pathlib import Path

from jinja2 import FileSystemLoader

LANGS = {"pt": "Português", "en": "English", "es": "Español"}
HTML_LANG = {"pt": "pt-BR", "en": "en", "es": "es"}
_dir = Path(__file__).parent / "locales"
_lang = "pt"


def system_lang() -> str:
    """Idioma do Windows, se for um dos que o app tem; senão inglês."""
    code = ""
    if os.name == "nt":
        try:
            import ctypes
            import locale
            code = locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage(), "")
        except Exception:
            code = ""
    code = (code or os.environ.get("LANG", "pt"))[:2].lower()
    return code if code in LANGS else "en"


def system_country() -> str:
    """País do Windows ou TAGWISE_COUNTRY (define a loja do iTunes pesquisada). Brasil se não der para saber."""
    env = os.environ.get("TAGWISE_COUNTRY", "").strip().upper()
    if re.fullmatch("[A-Z]{2}", env):
        return env
    if os.name == "nt":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(16)
            if ctypes.windll.kernel32.GetUserDefaultGeoName(buf, 16) and re.fullmatch("[A-Z]{2}", buf.value):
                return buf.value
        except Exception:
            pass
    return "BR"


def set_lang(code: str | None) -> None:
    global _lang
    _lang = code if code in LANGS else system_lang()


def lang() -> str:
    return _lang


@lru_cache(maxsize=None)
def catalog(code: str) -> dict:
    """{"html": {...}, "msg": {...}, "js": {...}} — português -> idioma."""
    cat, sec = {"html": {}, "msg": {}, "js": {}}, None
    if code == "pt":
        return cat
    for line in (_dir / "strings.tsv").read_text(encoding="utf-8").splitlines():
        if line.startswith("[") and line.strip("[]") in cat:
            sec = line.strip("[]")
        elif sec and "\t" in line:
            cols = line.split("\t")
            cat[sec][cols[0]] = cols[{"en": 1, "es": 2}[code]]
    return cat


# ---------- mensagens do Python ----------
@lru_cache(maxsize=None)
def _patterns(code: str) -> list[tuple]:
    """Mensagens com trechos variáveis ('{0} de {1} músicas'): as mais específicas primeiro."""
    out = []
    for k, v in catalog(code)["msg"].items():
        if "{" in k:
            rx = re.sub(r"\\\{(\d)\\\}", r"(?P<g\1>.*?)", re.escape(k))
            out.append((len(re.sub(r"\{\d\}", "", k)), re.compile(rx + r"\Z", re.S), v))
    return [(rx, v) for _, rx, v in sorted(out, key=lambda x: -x[0])]


@lru_cache(maxsize=4096)
def _tr(code: str, s: str) -> str:
    cat = catalog(code)["msg"]
    if s in cat:
        return cat[s]
    if " · " in s:  # mensagens somadas: cada parte por si
        return " · ".join(_tr(code, p) for p in s.split(" · "))
    for rx, v in _patterns(code):
        m = rx.match(s)
        if m:
            return re.sub(r"\{(\d)\}", lambda g: _tr_arg(code, m.group(f"g{g.group(1)}")), v)
    return s


def _tr_arg(code: str, s: str) -> str:
    """O trecho variável pode ser outra mensagem conhecida (nunca por aproximação)."""
    return catalog(code)["msg"].get(s, s)


def tr(s):
    """Traduz uma mensagem do app para o idioma atual. O que não conhece volta igual."""
    return s if _lang == "pt" or not isinstance(s, str) or not s else _tr(_lang, s)


# ---------- templates ----------
_JINJA = r"\{\{.*?\}\}|\{%.*?%\}|\{#.*?#\}"
_TAG = (r"</?[a-zA-Z](?:" + _JINJA + r"|\"(?:" + _JINJA + r"|[^\"])*\"|'(?:" + _JINJA + r"|[^'])*'|[^<>\"'{]|\{(?![{%#]))*>")
TOKEN = re.compile(f"(?P<code><(?:script|style)\\b.*?</(?:script|style)>)|(?P<html><!--.*?-->|<!doctype[^>]*>)|"
                   f"(?P<expr>\\{{\\{{.*?\\}}\\}})|(?P<stmt>\\{{%.*?%\\}}|\\{{#.*?#\\}})|(?P<tag>{_TAG})|(?P<text>[^<{{]+|.)",
                   re.S | re.I)
INLINE = {"b", "a", "code", "em", "strong", "i", "br"}
ATTR = re.compile(r"(?<![\w-])(title|placeholder|aria-label|alt|data-busy|data-sub)=\"((?:" + _JINJA + r"|[^\"])*)\"", re.S)
CONFIRM = re.compile(r"(confirm\(')((?:[^'\\]|\\.)*)(')")
LITERAL = re.compile(r"'((?:[^'\\\n]|\\.)*)'|\"((?:[^\"\\\n]|\\.)*)\"")
WORD = re.compile(r"[A-Za-zÀ-ÿ]{2,}")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def split_key(parts: list[str], kinds: list[str]) -> tuple[str, list[str]]:
    """Trecho de tela -> (chave com {0}, {1}... no lugar de tags e variáveis, valores)."""
    key, vals = "", []
    for p, k in zip(parts, kinds):
        if k == "text":
            key += p
        else:
            key += "{%d}" % len(vals)
            vals.append(p)
    return key, vals


def translate_source(src: str, find) -> str:
    """Troca os textos de um template. find(tipo, texto) devolve a tradução ou None."""
    out, run, kinds = [], [], []

    def literals(code: str) -> str:
        def one(m):
            q = m.group(0)[0]
            text = m.group(1) if q == "'" else m.group(2)
            t = find("lit", text) if WORD.search(text or "") else None
            return m.group(0) if t is None else q + t.replace(q, "\\" + q if q == "'" else "&quot;") + q
        return LITERAL.sub(one, code)

    def attrs(tag: str) -> str:
        def one(m):
            v = m.group(2)
            if "{{" in v or "{%" in v:
                parts = re.split(f"({_JINJA})", v, flags=re.S)
                new = "".join(p if p.startswith("{") else  # as expressões já foram traduzidas abaixo
                              _pad(p, find("attr", _norm(p))) if WORD.search(p) else p for p in parts)
            else:
                new = _pad(v, find("attr", _norm(v))) if WORD.search(v) else v
            return f'{m.group(1)}="{new}"'
        tag = re.sub(r"[{][{].*?[}][}]", lambda m: literals(m.group(0)), tag, flags=re.S)
        tag = ATTR.sub(one, tag)
        tag = CONFIRM.sub(lambda m: m.group(1) + (find("attr", _norm(m.group(2))) or m.group(2)) + m.group(3), tag)
        return tag

    def flush():
        if not run:
            return
        key, vals = split_key(run, kinds)
        plain = re.sub(r"\{\d+\}", "", key)
        if WORD.search(re.sub(r"&\w+;", "", plain)):
            t = find("html", _norm(key))
            if t is not None:
                lead = key[:len(key) - len(key.lstrip())]
                tail = key[len(key.rstrip()):]
                key = lead + t + tail
        out.append(re.sub(r"\{(\d+)\}", lambda m: vals[int(m.group(1))], key))
        run.clear()
        kinds.clear()

    for m in TOKEN.finditer(src):
        kind, s = m.lastgroup, m.group(0)
        if kind == "text":
            run.append(s); kinds.append("text")
        elif kind == "expr":
            run.append(literals(s)); kinds.append("expr")
        elif kind == "tag" and re.match(r"</?([a-zA-Z0-9]+)", s).group(1).lower() in INLINE:
            run.append(attrs(s)); kinds.append("tag")
        else:
            flush()
            out.append(attrs(s) if kind == "tag" else literals(s) if kind == "stmt" and not s.startswith("{#") else s)
    flush()
    return "".join(out)


def _pad(old: str, new: str | None) -> str:
    if new is None:
        return old
    return old[:len(old) - len(old.lstrip())] + new + old[len(old.rstrip()):]


def finder(code: str):
    cat = catalog(code)
    return lambda kind, s: cat["html"].get(s)


class TranslatingLoader(FileSystemLoader):
    """Carrega os templates já no idioma (o Jinja guarda cada idioma separado, por carregador)."""

    def __init__(self, path: str, code: str):
        super().__init__(path)
        self.code = code

    def get_source(self, environment, template):
        src, name, fresh = super().get_source(environment, template)
        return src if self.code == "pt" else translate_source(src, finder(self.code)), name, fresh


_loaders: dict[str, TranslatingLoader] = {}


def use_templates(env) -> None:
    """Deixa o ambiente do Jinja no idioma atual."""
    if _lang not in _loaders:
        _loaders[_lang] = TranslatingLoader(str(Path(__file__).parent / "templates"), _lang)
    env.loader = _loaders[_lang]
