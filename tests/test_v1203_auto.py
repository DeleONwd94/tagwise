"""1.2.0.3 (regra A): com o som confirmado, diferença só de ano/faixa não barra a organização automática."""
import json

import pytest

from mlo.auto import is_safe

BASE = ["Confirmado em 2 fontes (Deezer + iTunes)", "Som confirmado"]


def row(*issues, source="deezer"):
    return {"confidence": 100, "online_status": "found", "source": source, "dup_of": None,
            "issues": json.dumps(list(issues), ensure_ascii=False)}


@pytest.mark.parametrize("diff", ["Online diz: ano 2023", "Online diz: faixa 1 (pelo ID do MusicBrainz)",
                                  "Online diz: ano 2023, faixa 4"])
def test_minor_diff_with_sound_is_safe(diff):
    assert is_safe(row(*BASE, diff))


@pytest.mark.parametrize("diff", ["Online diz: álbum “X”", "Online diz: título “X” (pelo ID do MusicBrainz)",
                                  "Online diz: artista “Y” (pelo ID do MusicBrainz)", "Online diz: ano 2023, álbum “X”"])
def test_major_diff_still_blocks(diff):
    assert not is_safe(row(*BASE, diff))


def test_minor_diff_without_sound_still_blocks():
    assert not is_safe(row("Confirmado em 2 fontes (Deezer + iTunes)", "Online diz: ano 2023"))


def test_minor_diff_with_acoustid_is_safe():
    assert is_safe(row("Online diz: faixa 3", source="acoustid"))


def test_other_doubts_still_block():
    assert not is_safe(row(*BASE, "Online diz: ano 2023", "Pelo som (AcoustID) parece: X – Y"))
