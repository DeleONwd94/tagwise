"""1.2.0.8: tela inicial no modo servidor, país da loja do iTunes no Docker e pasta com artistas misturados."""
import re
from pathlib import Path

from mlo import i18n
from tests.conftest import make_wav
from tests.test_analyze_organize import _scan

JS = (Path(i18n.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")


def test_folders_script_survives_without_browse_button():
    """No servidor o botão data-browse não existe: usar o resultado sem conferir quebrava o resto do script
    (colar o caminho e o botão Analisar)."""
    assert not re.search(r'querySelector\("\[data-browse\]"\)\s*\.', JS)


def test_country_from_env(monkeypatch):
    monkeypatch.setenv("TAGWISE_COUNTRY", "pt")
    assert i18n.system_country() == "PT"
    monkeypatch.setenv("TAGWISE_COUNTRY", "Portugal")  # inválido: vale o padrão
    assert re.fullmatch("[A-Z]{2}", i18n.system_country())


def test_mixed_folder_keeps_each_album_artist(conn, tmp_path):
    """Pasta com músicas soltas de dois artistas: metade ser de um não faz o álbum do outro virar dele."""
    d = tmp_path / "downloads"
    j = _scan(conn, [
        make_wav(d / "a.wav", tags={"artist": "Lia Fields", "album": "Neon", "title": "Neon"}),
        make_wav(d / "b.wav", tags={"artist": "Lia Fields", "album": "Neon", "title": "City Glow"}),
        make_wav(d / "c.wav", tags={"artist": "The Navigators", "album": "Horizon", "title": "Horizon"}),
        make_wav(d / "d.wav", tags={"artist": "The Navigators", "album": "Horizon", "title": "Compass"})])
    got = {tuple(r) for r in conn.execute("SELECT p.album, p.albumartist FROM proposals p JOIN files f "
                                          "ON f.id=p.file_id WHERE f.job_id=?", (j,))}
    assert got == {("Neon", "Lia Fields"), ("Horizon", "The Navigators")}
