<p align="right"><b>Português</b> · <a href="README.en.md">English</a></p>
<p align="center"><img src="installer/tagwise.png" width="88" alt="Ícone do Tagwise"></p>
<h1 align="center">Tagwise</h1>
<p align="center">Organizador de biblioteca musical para Windows e servidores Docker, de código aberto.<br>
Identifica suas músicas, corrige as informações e organiza as pastas, sempre com a sua aprovação.</p>

<p align="center">
<a href="https://github.com/DeleONwd94/tagwise-releases/releases/latest"><img src="https://img.shields.io/github/v/release/DeleONwd94/tagwise-releases?label=vers%C3%A3o&color=2dd4bf" alt="Versão mais recente"></a>
<a href="https://github.com/DeleONwd94/tagwise/actions/workflows/tests.yml"><img src="https://github.com/DeleONwd94/tagwise/actions/workflows/tests.yml/badge.svg" alt="Testes"></a>
<a href="LICENSE"><img src="https://img.shields.io/badge/licen%C3%A7a-GPL--3.0-0f766e" alt="GPL-3.0"></a>
</p>

<p align="center"><b><a href="https://github.com/DeleONwd94/tagwise-releases/releases/latest">Baixar a versão mais recente</a> · <a href="server/README.md">Instalar com Docker</a></b></p>

![Lista de revisão do Tagwise: informações atuais ao lado das corrigidas, com capa e situação de cada música](docs/img/revisao.png)

## O que é

Coleções de música costumam ter arquivos sem artista, álbuns com nomes diferentes, faixas repetidas e pastas desorganizadas. O Tagwise analisa cada arquivo, compara com fontes online e mostra o que propõe mudar. Você revisa, ajusta se quiser e só então organiza.

No modo **Copiar**, os arquivos originais não são alterados. Toda organização pode ser desfeita.

## Recursos

| | |
|---|---|
| **Análise** | Compara metadados, nome do arquivo e pasta. Limpa títulos, unifica grafias de álbuns e encontra duplicatas. |
| **Pesquisa online** | Consulta Deezer, iTunes e MusicBrainz sem cadastro. Discogs e Last.fm são opcionais, com a sua chave. |
| **Conferência pelo som** | Compara o áudio do arquivo com a prévia oficial de 30 segundos. Se o nome bate mas o som não, apenas avisa. |
| **Álbuns** | Compara com a lista oficial de faixas e mostra o que falta. |
| **Qualidade** | Aponta bitrate baixo, FLAC possivelmente convertido de MP3, alta resolução falsa e arquivos corrompidos. |
| **Capas e letras** | Busca capas e letras, sincronizadas quando disponíveis. |
| **Organização** | Copia, move ou reorganiza no lugar, com prévia das pastas, formatos prontos ou personalizado e opção de desfazer. |
| **Desempenho** | Lê várias músicas ao mesmo tempo e reduz o ritmo quando o computador está ocupado. Funciona com pastas de rede (NAS). |
| **Idiomas** | Português do Brasil, inglês e espanhol. |

## Como funciona

### 1. Analisar
Escolha as pastas. Esta etapa é somente leitura.

![Tela inicial, com a escolha das pastas](docs/img/inicio.png)

### 2. Revisar
Veja o que vai mudar, edite, ouça e compare com os resultados online. Também dá para conferir quais faixas faltam em cada álbum.

![Tela de álbuns, com as faixas que faltam](docs/img/albuns.png)

### 3. Organizar
Confira a prévia das pastas antes de confirmar.

![Prévia da organização em pastas por artista e álbum](docs/img/previa.png)

<sub>As imagens usam uma biblioteca de demonstração, com artistas e músicas fictícios.</sub>

## Instalação

### Windows

1. Abra a [página da versão mais recente](https://github.com/DeleONwd94/tagwise-releases/releases/latest) e baixe `Tagwise-Setup-x.y.z.exe`.
2. Execute o instalador. Não é preciso ser administrador.
3. Abra o **Tagwise** pelo Menu Iniciar ou pela Área de Trabalho.

> **"O Windows protegeu o computador"?** O instalador ainda não tem assinatura digital. Clique em **Mais informações** e depois em **Executar assim mesmo**.

**Idioma:** o Tagwise segue o idioma do Windows. Para trocar, abra **Configurações → Idioma**.

**Atualizações:** ao abrir, o Tagwise verifica se há versão nova e pergunta antes de instalar.

**Requisitos:** Windows 10 ou 11. Internet para as pesquisas online.

### Docker (NAS ou servidor)

A mesma interface no navegador, com conta e senha, e uma pasta vigiada que se organiza sozinha. Imagem: `ghcr.io/deleonwd94/tagwise` (amd64 e arm64). Siga o [guia do servidor](server/README.md) e use na rede local ou por VPN.

## Privacidade

- Suas músicas não são enviadas para a internet. A conferência com a prévia é feita no seu computador.
- As pesquisas enviam informações como artista, título e álbum às fontes consultadas.
- O reconhecimento pelo AcoustID é opcional e envia a impressão digital do áudio, não a música.
- Chaves de acesso e histórico ficam guardados apenas no seu computador.

## Eficiência em uso real

O [relatório de eficiência](docs/RELATORIO_EFICIENCIA.md) mostra 13 dias de uso numa biblioteca de 27 mil músicas em NAS. Há também uma [avaliação com pontos fracos e comparação com o Picard](https://github.com/DeleONwd94/tagwise-releases/blob/main/docs/RELATORIO_TAGWISE.md).

## Desenvolvimento

Python 3.12, FastAPI, HTMX e SQLite, em janela própria com pywebview. O `run.bat` prepara o ambiente e abre o app no navegador.

```
.venv\Scripts\python -m pytest -q      # testes
.venv\Scripts\python tagwise.py        # abre em janela própria
build.bat                              # gera dist\Tagwise-Setup-<versão>.exe
```

Para reconhecer músicas pelo som, baixe o [fpcalc (Chromaprint)](https://acoustid.org/chromaprint) e coloque `fpcalc.exe` em `tools\`. Os testes do som e o `build.bat` precisam dele; o `build.bat` usa também o [Inno Setup 6](https://jrsoftware.org/isinfo.php).

| Módulo | Responsabilidade |
|---|---|
| `mlo/scanner.py`, `mlo/tags.py` | Leitura de arquivos e metadados |
| `mlo/analyze.py` | Comparação local e propostas de correção |
| `mlo/online.py`, `mlo/mb.py` | Pesquisa online e letras |
| `mlo/sound.py`, `mlo/fingerprint.py` | Impressão digital e conferência pelo som |
| `mlo/quality.py` | Qualidade do áudio |
| `mlo/albums.py`, `mlo/covers.py` | Álbuns e capas |
| `mlo/organize.py` | Organização e desfazer |
| `mlo/jobs.py`, `mlo/perf.py` | Tarefas em segundo plano e paralelismo |
| `mlo/auto.py` | Organização automática da pasta vigiada |
| `mlo/auth.py`, `mlo/account.py` | Conta e acesso do modo servidor |
| `mlo/web.py`, `mlo/desktop.py` | Interface e janela do aplicativo |

Os dados do app ficam em `%LOCALAPPDATA%\Tagwise`. Quer ajudar? Veja [CONTRIBUTING.md](CONTRIBUTING.md).

## Limitações conhecidas

- Músicas regionais, inéditas ou pouco divulgadas podem não existir nas fontes online.
- Nem toda música tem prévia para conferir o som, nem letra disponível.
- As notas das versões são, na maioria, em português.

## Problemas e sugestões

Abra uma [issue](https://github.com/DeleONwd94/tagwise/issues) informando a versão do Tagwise e o que aconteceu. Falhas de segurança: veja [SECURITY.md](SECURITY.md).

## Licença

[GPL-3.0](LICENSE) ou posterior. Você pode usar, estudar, mudar e redistribuir; versões modificadas que você distribuir precisam manter a mesma licença e o código aberto. Fora do repositório, o instalador inclui o [Chromaprint](https://acoustid.org/chromaprint) (fpcalc, com FFmpeg) e as bibliotecas Python de `requirements.txt`, cada uma com a sua licença; o [htmx](https://htmx.org) vem em `mlo/static/`.

<sub>Deezer, iTunes, MusicBrainz, Discogs, Last.fm, AcoustID e LRCLIB pertencem aos seus respectivos donos. O Tagwise não é afiliado a esses serviços.</sub>
