from mlo.tags import TAG_KEYS, read_tags
from tests.conftest import make_wav


def test_reads_wav_id3(tmp_path):
    p = make_wav(tmp_path / "a.wav", tags={"artist": "Zé Vaqueiro", "title": "Letícia", "tracknumber": "1"})
    r = read_tags(p)
    assert r.error is None
    assert r.tags["artist"] == "Zé Vaqueiro"
    assert r.tags["title"] == "Letícia"
    assert r.tags["tracknumber"] == "1"
    assert abs(r.duration - 1.0) < 0.1


def test_accent_space_path(tmp_path):
    p = make_wav(tmp_path / "Música Boa" / "01 - Ó.wav", tags={"artist": "X"})
    assert read_tags(p).tags["artist"] == "X"


def test_corrupt_file(tmp_path):
    p = tmp_path / "x.mp3"
    p.write_bytes(b"lixo" * 10)
    r = read_tags(p)
    assert r.error
    assert all(r.tags[k] is None for k in TAG_KEYS)


def test_no_tags(tmp_path):
    r = read_tags(make_wav(tmp_path / "b.wav"))
    assert r.error is None
    assert all(r.tags[k] is None for k in TAG_KEYS)
