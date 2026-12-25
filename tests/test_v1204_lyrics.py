"""1.2.0.4: a música chega onde já existe o .lrc dela (sobra de uma rodada anterior): a letra do
LRCLIB não pode virar 'X (2).lrc' (nenhum player lê; a 'X.lrc' que já está lá serve)."""
import pytest

from mlo import db, organize
from mlo.jobs import JobRunner
from tests.conftest import make_wav

TAGS = {"artist": "Ana", "album": "Disco", "title": "Song", "tracknumber": "1"}


@pytest.fixture
def runner(tmp_path):
    p = tmp_path / "j.db"
    c = db.connect(p); db.migrate(c); c.close()
    return JobRunner(p)


def test_lrclib_lyric_not_numbered_when_song_lrc_already_at_destination(runner, tmp_path):
    lib = tmp_path / "lib"
    old = lib / "Ana" / "Disco" / "01 - Song.lrc"
    old.parent.mkdir(parents=True)
    old.write_text("[00:01]la", encoding="utf-8")
    make_wav(tmp_path / "in" / "Song.wav", 1, TAGS)
    scan = runner.start_scan([tmp_path / "in"]); runner.wait(scan, 20)
    c = db.connect(runner.db_path)
    with c:
        c.execute("UPDATE proposals SET lyrics='[00:01]la'")
    c.close()
    org = runner.start_organize(scan, str(lib), "artist_album", "move", False, True, lyrics=True)
    runner.wait(org, 30)
    assert (lib / "Ana" / "Disco" / "01 - Song.wav").exists()
    assert old.read_text(encoding="utf-8") == "[00:01]la"
    assert not (lib / "Ana" / "Disco" / "01 - Song (2).lrc").exists()
