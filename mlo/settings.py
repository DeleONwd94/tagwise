"""Preferências do usuário (arquivo settings.json na pasta de dados do app)."""
import json
from pathlib import Path

DEFAULTS = {
    "clean_start": True,      # ao abrir o app, não mostrar análises de sessões anteriores
    "default_dest": "",       # pasta de destino sugerida em Organizar
    "default_mode": "copy",   # copy | move
    "default_pattern": "artist_album",
    "extras_images": True,    # levar imagens da pasta (cover.jpg, folder.jpg...)
    "extras_lyrics": True,    # levar letras (.lrc/.txt com o mesmo nome da música)
    "discogs_token": "",      # fontes opcionais: cada usuário usa a própria chave
    "lastfm_key": "",
    "vagalume_key": "",       # letras de músicas brasileiras (chave grátis)
    "language": "",           # pt | en | es; vazio = idioma do Windows
    "auto_extras": True,      # buscar capa e letra sozinho depois da pesquisa online
    "acoustid_key": "",       # reconhecimento pelo som (chave grátis em acoustid.org)
    "custom_pattern": "{albumartist}/{year} - {album}/{track} - {title}",  # formato personalizado
    # organização automática (modo servidor): pasta vigiada -> biblioteca, só o que tem certeza
    "auto_enabled": False,
    "auto_watch": "",         # pasta vigiada (ex.: _MOVER)
    "auto_dest": "",          # biblioteca (ex.: Storage)
    "auto_hold": "",          # onde ficam _Revisar e _Substituídas (vazio = dentro da pasta vigiada)
    "auto_pattern": "artist_album",
    "discard_dir": "",        # para onde vão as músicas descartadas na revisão (vazio = pergunta na 1ª vez)
    "trash_dir": "",          # lixeira (NAS ou pasta de rede); vazio = pergunta na 1ª vez
    "setup_done": False,      # configuração rápida feita ou dispensada
    "setup_base": "",         # pasta principal escolhida nela
    # varredura da biblioteca (modo servidor): uma vez por mês
    "check_enabled": False,
    "check_mode": "new",      # new = só o que entrou ou mudou | all = ler tudo de novo
    "check_day": 1,           # 1 a 28
    "check_hour": 2,
    "check_since": 0,         # quando foi ligada: a primeira roda na próxima hora marcada
    "auto_interval": 10,      # minutos entre uma rodada e outra (mínimo 1)
}


def load(base: Path) -> dict:
    s = dict(DEFAULTS)
    try:
        data = json.loads((Path(base) / "settings.json").read_text(encoding="utf-8"))
        s.update({k: v for k, v in data.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return s


def save(base: Path, values: dict) -> dict:
    s = load(base)
    s.update({k: v for k, v in values.items() if k in DEFAULTS})
    (Path(base) / "settings.json").write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    return s
