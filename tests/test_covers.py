from mutagen.wave import WAVE

from mlo import covers, online, organize
from tests.conftest import make_wav

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100


def test_embed_grava_capa_uma_vez(tmp_path, monkeypatch):
    f = make_wav(tmp_path / "a.wav", tags={"title": "X"})
    calls = []
    monkeypatch.setattr(covers, "fetch", lambda url: calls.append(url) or JPEG)
    assert covers.embed(f, "http://x/c.jpg") is None
    pics = WAVE(str(f)).tags.getall("APIC")
    assert len(pics) == 1 and pics[0].data == JPEG and pics[0].mime == "image/jpeg"
    covers.embed(f, "http://x/c.jpg")  # já tem capa: não baixa de novo
    assert len(calls) == 1


def test_embed_falha_de_rede_vira_aviso(tmp_path, monkeypatch):
    f = make_wav(tmp_path / "a.wav", tags={"title": "X"})
    def boom(url):
        raise OSError("offline")
    monkeypatch.setattr(covers, "fetch", boom)
    assert covers.embed(f, "http://x/c.jpg") == "capa não gravada (OSError)"


def test_write_tags_inclui_capa(tmp_path, monkeypatch):
    f = make_wav(tmp_path / "a.wav", tags={"title": "X"})
    monkeypatch.setattr(covers, "fetch", lambda url: JPEG)
    assert organize.write_tags(f, {"title": "Novo", "cover": "http://x/c.jpg"}) is None
    assert WAVE(str(f)).tags.getall("APIC")


def test_detail_of_pede_capa_grande():
    it = {"source": "itunes", "title": "T", "cover": "https://a/200x200bb.jpg"}
    assert online.detail_of(it)["cover"] == "https://a/600x600bb.jpg"
    mb = {"source": "musicbrainz", "cover": None, "cover_hi": "https://caa/front-500"}
    assert online.detail_of(mb)["cover"] == "https://caa/front-500"
