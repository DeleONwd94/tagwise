# Tagwise: relatório de eficiência em uso real

Números de 13 dias de uso numa biblioteca real (24/11 a 06/12/2026), tirados do banco local do app e do `tagwise.log`. O Tagwise não envia telemetria, então tudo aqui veio da máquina do próprio usuário.

## Resumo

| Etapa | Resultado | Eficiência |
|---|---|---|
| Leitura de arquivos e tags | 41.953 leituras, 5 erros | **99,99%** |
| Impressão digital do áudio | 26.134 de 27.175 arquivos | **96,2%** da biblioteca |
| Identificação online | 2.739 de 2.847 pesquisas | **96,2%** encontradas |
| Confiança das propostas | 27.095 propostas com confiança ≥ 90 | **99,7%** |
| Correção manual necessária | 49 de 27.175 propostas | **0,18%** |
| Organização de arquivos | 58.295 operações concluídas | **99,06%** sem falha |
| Juntar duas bibliotecas (HD → SSD) | 6.812 músicas movidas, 5 separadas por engano como duplicata | **99,92%** |
| Desfazer | 995 de 995 operações | **100%** |
| Tarefas concluídas | 115 de 118 (sem contar 3 canceladas pelo usuário) | **97,5%** |
| Álbuns identificados | 781 de 1.140 | **68,5%** |
| Letras encontradas | 3.980 de 5.528 | **72,0%** |

O app nunca apagou nem sobrescreveu uma música. Quando o destino já existia, ele recusou a operação. O único erro de classificação relevante foi da versão 1.1.8, que separou 5 músicas como duplicata sem serem (seção 10). Elas ficaram intactas na pasta de duplicadas. O erro foi corrigido na 1.1.9.

## A biblioteca testada

- **27.175 arquivos**, 757 GB, cerca de 1.732 horas de música.
- **76,0% sem perdas**: FLAC 20.587, MP3 3.527, M4A 2.991, APE/WavPack/OGG 70.
- Os arquivos ficavam num NAS e eram acessados pela rede (SMB, 1 Gbps), não num disco local. Isso pesa nos tempos e explica parte dos erros.
- **121 tarefas** no período: leitura, impressão digital, identificação, álbuns, capas, letras, qualidade, organização e desfazer.

## Detalhe por etapa

### 1. Leitura de arquivos e tags
- 20 tarefas, **41.953 arquivos lidos**, 5 erros, ou seja **99,99%**.
- Depois de tudo, só 2 arquivos ficaram com erro de leitura no banco: um truncado (0 bytes) e um que sumiu do disco durante a leitura.
- Velocidade média de **~1.940 arquivos por minuto** pela rede.

### 2. Impressão digital e conferência pelo som
- **96,2% da biblioteca** ficou com impressão digital calculada (26.134 arquivos).
- Nas tarefas concluídas: 19.255 arquivos processados e 387 erros, ou seja **98,0%**.
- **Os 387 erros foram todos quedas da conexão com o NAS** (`WinError 53`, caminho de rede não encontrado). Sem contar a rede, nenhum erro veio do app.
- Velocidade média de **~170 arquivos por minuto**, decodificando o áudio pela rede.

### 3. Identificação online
Esta etapa só pesquisa os arquivos marcados com problema. Arquivos com tags corretas não vão para a internet.

| Resultado | Arquivos | % |
|---|---|---|
| Encontrado | 2.739 | **96,2%** |
| Incerto (vai para revisão) | 24 | 0,8% |
| Não encontrado | 5 | 0,2% |
| Falhou (o serviço não respondeu) | 79 | 2,8% |

- Todas as 79 falhas foram serviços externos que não responderam a tempo (Last.fm e MusicBrainz). O app não travou em nenhuma delas.
- **Onde foi encontrado:** Deezer 91,2%, iTunes 3,3%, Discogs 2,7%, MusicBrainz 2,6%, Last.fm 0,1%.
- **Confirmações extras:** 3.401 arquivos confirmados pelo som no AcoustID, 2.584 confirmados comparando com a prévia de áudio e 205 confirmados em 3 ou 4 fontes diferentes.
- Velocidade média de **~53 arquivos por minuto**, incluindo as esperas para não exceder os limites das APIs.

### 4. Qualidade das propostas
- **99,2%** das propostas saíram com confiança 100, e **99,7%** com confiança 90 ou mais.
- Só **31 propostas (0,1%)** ficaram abaixo de 70. Essas vão destacadas para revisão.
- O usuário precisou **editar à mão só 49 propostas (0,18%)**.

### 5. Duplicatas
- **7.092 arquivos (26,1%)** foram marcados como possível duplicata.
- A comparação pelo som separa remix, ao vivo e instrumental da versão original, mesmo quando o começo da música é igual.

### 6. Análise de qualidade do áudio
Foram analisados 26.130 arquivos (96,2%), e **3.181 (12,2%)** foram sinalizados:

| Problema encontrado | Ocorrências |
|---|---|
| Qualidade baixa (≤ ~140 kbps) | 2.833 |
| FLAC que provavelmente é um MP3 convertido (pelo corte de frequência) | 261 |
| Arquivo corrompido (não decodifica) | 52 |
| "Alta resolução" falsa (o som só vai até ~21 kHz, como um CD) | 32 |
| Taxa de amostragem baixa | 5 |

### 7. Álbuns
- **781 de 1.140 álbuns identificados (68,5%)**: 754 pelo Deezer e 27 pelo iTunes.
- Entre os do Deezer: 373 completos (49,5%), 157 com 80% ou mais das faixas (20,8%) e 224 com menos de 80% (29,7%).
- No total, a biblioteca tinha **73,8% das faixas oficiais** desses álbuns (6.680 de 9.046). O app lista as que faltam.

### 8. Letras e capas
- **Letras:** encontradas para 3.980 de 5.528 músicas pesquisadas, ou seja **72,0%**.
- **Capas:** 4.887 propostas com capa. Houve 41 falhas ao baixar capas (erro HTTP da fonte).

### 9. Organização de arquivos
Foram registradas 68.429 operações. Esse número inclui arquivos que acompanham as músicas, como letras `.lrc` e capas, por isso é maior que o número de músicas.

| Resultado | Operações |
|---|---|
| Concluídas (mover ou copiar) | 58.295 |
| Desfeitas a pedido do usuário | 995 |
| Puladas: o arquivo de origem já não existia | 8.583 |
| Recusadas: o destino já existia (proteção contra sobrescrever) | 366 |
| Acesso negado pela pasta de rede | 189 |
| Erro do próprio app | 1 |

- Descontando as puladas e as desfeitas, **99,06% das operações foram concluídas** (58.295 de 58.851). Erro do próprio app houve **1 (0,002%)**.
- 7 operações terminaram com aviso: tags (6) ou capa (1) não gravadas. O arquivo foi movido mesmo assim.
- **Sobre as 8.583 puladas:** 8.557 delas vieram de duas tarefas de "separar duplicadas" rodadas com 2 minutos de diferença sobre a mesma análise. A segunda tentou mover arquivos que a primeira já tinha movido, e o app pulou cada um com segurança.
- **Sobre as 366 recusadas:** 130 delas foram de uma única organização em 06/12. Eram músicas de uma pasta nova que já existiam na biblioteca com o mesmo nome e o mesmo tamanho, ou seja, cópias idênticas. O app não sobrescreveu nada e deixou os arquivos onde estavam.
- **Desfazer:** 995 de 995 operações revertidas (**100%**).
- Velocidade média de **~255 itens por minuto** pela rede.

### 10. Caso real: juntar duas bibliotecas (HD → SSD)
Em 04/12 o usuário juntou uma biblioteca antiga num HD com a biblioteca principal no SSD, com o app movendo os arquivos e separando as duplicatas.

- **6.812 músicas movidas**, nenhuma sobrescrita. Em 2.035 casos já havia um arquivo com o mesmo nome no destino; o app gravou a nova com "(2)" no nome em vez de substituir.
- **~6.100 pares de duplicatas resolvidos (~90%).** Sobraram cerca de 644 possíveis duplicatas: a mesma música em pastas de álbum com nomes diferentes, que a comparação não juntou.
- Na pasta de duplicadas havia **5 músicas que não eram duplicatas (0,08%)**: quatro instrumentais ou mixagens alternativas e uma versão ao vivo, que a versão 1.1.8 confundiu com a original porque o começo do áudio era igual. O app só as moveu para a pasta de duplicadas, sem apagar nada; elas se perderam quando o usuário apagou a pasta sem revisar.
- **Correção na 1.1.9:** a comparação pelo som agora respeita marcas de versão (remix, ao vivo, instrumental, extended etc.). Os 5 casos reais foram repetidos com as impressões digitais guardadas: a 1.1.8 junta os 5, a 1.1.9 mantém os 5 separados, e uma duplicata verdadeira usada como controle continua sendo detectada. Os 166 testes automatizados passam.

### 11. Caso real: músicas novas (06/12)
Uma rodada completa sobre 1.077 arquivos novos (downloads recentes e uma pasta antiga):

- Leitura em 45 s, som e qualidade de 925 músicas em ~9 min (35 alertas de qualidade).
- Só 31 músicas tinham problema de tag e foram pesquisadas online: 30 encontradas, 1 sem resposta do serviço.
- 11 duplicatas separadas antes de organizar.
- Organização: 1.490 operações concluídas (683 músicas, 800 letras e 7 capas) e 130 recusadas por já existirem no destino (cópias idênticas, ver seção 9).

## Onde ainda dá para melhorar

1. **Plano de organização antigo.** Depois de executar um plano, o app ainda deixa executar outro baseado na mesma análise. Foi isso que gerou as 8.557 operações puladas. A correção é marcar o plano como usado ou pedir uma nova análise antes.
2. **Quedas de rede.** Os 387 erros da conferência pelo som eram recuperáveis. Tentar de novo automaticamente depois de alguns segundos resolveria a maioria.
3. **Serviços que não respondem.** As 78 pesquisas sem resposta do Last.fm e do MusicBrainz poderiam ser repetidas mais tarde, sem o usuário precisar pedir.
4. **Cobertura de letras (67%) e de álbuns (68,5%).** Mais fontes de letras e uma busca de álbuns que aceite edições regionais ou deluxe aumentariam esses números.
5. **Capas.** As 41 falhas de download poderiam usar uma fonte alternativa automaticamente.
6. **Duplicatas contra a biblioteca já organizada.** Ao ler uma pasta nova, o app só procura duplicatas dentro dela. As 130 cópias idênticas só apareceram na hora de mover, como "destino já existe". Comparar também com a biblioteca de destino pegaria isso antes.
7. **Mensagem de "Tentar de novo".** Quando o destino já tem um arquivo idêntico, repetir não resolve. O app deveria dizer que é cópia idêntica e oferecer separar como duplicata.
8. **Duplicatas com nome de álbum diferente.** As ~644 sobras da fusão HD → SSD são a mesma música em pastas de álbum com nomes diferentes. Comparar pelo som entre álbuns resolveria a maior parte.
9. **Tarefas repetidas ao mesmo tempo.** Em 06/12 duas buscas de letras rodaram em paralelo sobre a mesma leitura (uma automática e uma manual). O app deveria impedir ou juntar as duas.
10. **Revisar a pasta de duplicadas.** As 5 músicas da seção 10 foram apagadas junto com a pasta sem revisão. Mostrar ao lado de cada arquivo separado qual é a "original" correspondente, e avisar quando o motivo for só a semelhança do som, facilitaria conferir antes de apagar.

## Como os números foram calculados

- **Fontes:** banco `library.db` (tabelas `jobs`, `files`, `proposals`, `operations`, `albums`) e `tagwise.log`, ambos na pasta local do app.
- **Eficiência de cada etapa:** itens concluídos sem erro ÷ itens processados. Quando o erro veio de fora do app (queda de rede, permissão do NAS, serviço online fora do ar), isso está indicado na própria etapa.
- **Velocidades:** itens ÷ tempo somado das tarefas daquela etapa.
- O período cobre várias versões até a **1.1.9**.
- Nenhum nome de arquivo, caminho ou dado pessoal foi incluído neste relatório.
