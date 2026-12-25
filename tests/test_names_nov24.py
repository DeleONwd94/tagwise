"""Casos reais (Zé Vaqueiro): artista no fim do nome do arquivo ou só no nome da pasta."""
import json

from mlo import analyze, online
from mlo.scanner import scan_file
from tests.conftest import make_wav


def _scan(conn, root, specs):
    job = conn.execute("INSERT INTO jobs(kind,status,roots,created_at,updated_at) "
                       "VALUES('scan','running',?,'x','x')", (json.dumps([str(root)]),)).lastrowid
    for i, (rel, tags) in enumerate(specs):
        scan_file(conn, make_wav(root / rel, 1 + i / 10, tags=tags), job)
    analyze.analyze_job(conn, job)
    return [dict(r) for r in conn.execute(
        "SELECT p.* FROM proposals p JOIN files f ON f.id=p.file_id WHERE f.job_id=? ORDER BY p.file_id", (job,))]


PREVIAS = "Ze Vaqueiro - Previas do Diamante"
BELEM = "Ze Vaqueiro - Diamante Pt. 1 Ao Vivo em Belem"


def _ze(conn, tmp_path):
    return _scan(conn, tmp_path / "teste geral", [
        (f"{PREVIAS}/01 - TRAIDOR - Zé Vaqueiro.wav", {"title": "Traidor", "tracknumber": "1"}),
        (f"{PREVIAS}/04 - MUNDO PARALELO.wav", {"title": "Mundo paralelo_44-1k@24", "tracknumber": "1"}),
        (f"{PREVIAS}/16 - ANTÔNIMOS - Zé Vaqueiro.wav", {"title": "Anonimo", "tracknumber": "1"}),
        (f"{PREVIAS}/17 - TE AMO - Zé Vaqueiro.wav", {"title": "Te amo", "tracknumber": "1"}),
        (f"{BELEM}/02 - TEMPO PERDIDO feat João Gomes - Ao Vivo em Belém.wav", None),
        (f"{BELEM}/04 - TRAIDOR - Ao Vivo em Belém.wav", None),
        (f"{BELEM}/08 - NAMORA SÓ - Ao Vivo em Belém.wav", None)])


def test_artist_last_in_filename_and_folder(conn, tmp_path):
    r = _ze(conn, tmp_path)
    assert [x["artist"] for x in r[:4]] == ["Zé Vaqueiro"] * 4
    assert {x["albumartist"] for x in r} == {"Zé Vaqueiro"}
    assert [x["title"].upper() for x in r[:4]] == ["TRAIDOR", "MUNDO PARALELO", "ANTÔNIMOS", "TE AMO"]
    assert [x["tracknumber"] for x in r[:4]] == ["1", "4", "16", "17"]
    assert {x["album"] for x in r[:4]} == {"Previas do Diamante"}


def test_version_is_not_the_title(conn, tmp_path):
    r = _ze(conn, tmp_path)[4:]
    assert [x["title"] for x in r] == ["TEMPO PERDIDO (Ao Vivo em Belém)", "TRAIDOR (Ao Vivo em Belém)",
                                       "NAMORA SÓ (Ao Vivo em Belém)"]
    assert r[0]["artist"] == "Zé Vaqueiro feat. João Gomes" and r[1]["artist"] == "Zé Vaqueiro"


def test_general_folder_is_never_the_artist(conn, tmp_path):
    r = _scan(conn, tmp_path / "teste geral", [("No Shape/MASTER NO SHAPE.wav", None),
                                               ("EP2/Papaparedão.wav", None), ("EP2/Outra.wav", None),
                                               ("solta.wav", None), ("solta 2.wav", None)])
    assert all(x["artist"] is None for x in r)
    assert all(x["album"] != "teste geral" for x in r)


def test_artist_folder_inside_root_still_works(conn, tmp_path):
    r = _scan(conn, tmp_path / "geral", [("Zé/Disco/01 - A.wav", None), ("Zé/Disco/02 - B.wav", None)])
    assert {(x["artist"], x["album"]) for x in r} == {("Zé", "Disco")}


def test_artist_first_still_works(conn, tmp_path):
    r = _scan(conn, tmp_path / "g", [("Coletânea/01 - Ana - Uma.wav", None), ("Coletânea/02 - Bia - Duas.wav", None),
                                     ("Coletânea/03 - Caio - Três (Ao Vivo).wav", None)])
    assert [(x["artist"], x["title"]) for x in r] == [("Ana", "Uma"), ("Bia", "Duas"), ("Caio", "Três (Ao Vivo)")]


def test_known_artist_swaps_folder_and_file(conn, tmp_path):
    r = _scan(conn, tmp_path / "g", [("x/Trem.wav", {"artist": "Luan Pereira", "title": "Trem"}),
                                     ("MOLETOM - Luan Pereira/MOLETOM - Luan Pereira.wav", None)])
    assert (r[1]["artist"], r[1]["title"]) == ("Luan Pereira", "MOLETOM")


def test_typo_in_title_needs_same_duration():
    prop = {"title": "NESSA HORAS (Ao Vivo em Belém)", "artist": "Ze Vaqueiro", "album": None}
    hit = {"title": "Nessas Horas (Ao Vivo em Belém)", "artist": "Zé Vaqueiro", "album": "D", "duration": 200}
    assert online._pick([hit], prop, 200.2) is hit
    assert online._pick([hit], prop, 206) is None
    assert online._pick([hit], prop, None) is None
    # mesmo sufixo não torna parecidas duas músicas diferentes
    assert online._pick([dict(hit, title="Namora Só (Ao Vivo em Belém)")], prop, 200.2) is None
    # partes/volumes diferentes não são erro de digitação
    assert online._pick([dict(hit, title="Medley Brega 2")], dict(prop, title="Medley Brega 1"), 200) is None


def test_featured_artist_first_with_folder_of_both(conn, tmp_path):
    r = _scan(conn, tmp_path / "g", [
        ("Luan Pereira e Ana Castela - Chama/Luan Pereira ft. Ana Castela - Chama.wav", None),
        ("Luan Pereira e Leo e Raphael - Peao/Luan Pereira ft. Léo e Raphael - Peão.wav", None),
        ("MOLETOM - Luan Pereira Gustavo Mioto/MOLETOM - Luan Pereira, Gustavo Mioto.wav", None)])
    assert [(x["artist"], x["title"]) for x in r] == [
        ("Luan Pereira ft. Ana Castela", "Chama"), ("Luan Pereira ft. Léo e Raphael", "Peão"),
        ("Luan Pereira, Gustavo Mioto", "MOLETOM")]


def test_wrong_tags_elsewhere_do_not_teach_wrong_artist(conn, tmp_path):
    """Uma pasta já gravada errada (artista 'TRAIDOR') não pode inverter os arquivos bons."""
    r = _scan(conn, tmp_path / "g", [
        ("ruim/01 - x.wav", {"artist": "TRAIDOR", "title": "Ao Vivo"}),
        (f"{PREVIAS}/01 - TRAIDOR - Zé Vaqueiro.wav", {"title": "Traidor"}),
        (f"{PREVIAS}/02 - MINI EU - Zé Vaqueiro.wav", {"title": "Mini eu"})])
    assert [x["artist"] for x in r[1:]] == ["Zé Vaqueiro"] * 2


def test_album_folder_chosen_directly(conn, tmp_path):
    r = _scan(conn, tmp_path / BELEM, [("04 - TRAIDOR - Ao Vivo em Belém.wav", None),
                                       ("08 - NAMORA SÓ - Ao Vivo em Belém.wav", None)])
    assert {(x["artist"], x["album"]) for x in r} == {("Ze Vaqueiro", "Diamante Pt. 1 Ao Vivo em Belem")}
