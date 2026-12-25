import wave
from pathlib import Path

import pytest
from mutagen.id3 import TALB, TCON, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK
from mutagen.wave import WAVE

from mlo import db

FRAMES = {"title": TIT2, "artist": TPE1, "album": TALB, "albumartist": TPE2,
          "date": TDRC, "tracknumber": TRCK, "discnumber": TPOS, "genre": TCON}


def make_wav(path: Path, seconds: float = 1, tags: dict | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * int(8000 * seconds))
    if tags:
        f = WAVE(str(path))
        f.add_tags()
        for k, v in tags.items():
            f.tags.add(FRAMES[k](encoding=3, text=v))
        f.save()
    return path


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.migrate(c)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def _no_auto_network(request, monkeypatch):
    """Nos testes a busca automática de capa/letra só roda em quem pede (marca auto_extras)."""
    from mlo import i18n
    monkeypatch.setattr(i18n, "system_lang", lambda: "pt")
    i18n.set_lang("pt")
    if "auto_extras" not in request.keywords:
        from mlo.jobs import JobRunner
        monkeypatch.setattr(JobRunner, "_auto_extras", lambda self, j: None)
        monkeypatch.setattr(JobRunner, "lyrics_for", lambda self, f: None)


def pytest_configure(config):
    config.addinivalue_line("markers", "auto_extras: busca automática de capa e letra ligada")


@pytest.fixture(autouse=True)
def _login_limits():
    """As tentativas de senha errada ficam em memória: um teste não pode bloquear o login do seguinte."""
    from mlo import auth
    auth.FAILS.clear()
    auth.BLOCKED.clear()


@pytest.fixture(autouse=True)
def _no_mb_cache():
    """O cache do MusicBrainz de um teste não pode responder ao seguinte."""
    from mlo import mb
    mb._cache["path"] = None
