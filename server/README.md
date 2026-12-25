<p align="right"><b>Português</b> · <a href="README.en.md">English</a></p>

# Tagwise Servidor (Docker)

O mesmo Tagwise num contêiner: abre pelo navegador (PC ou celular), com conta e senha, e pode organizar sozinho uma pasta vigiada.

## Instalar

1. Baixe o [compose.yaml](compose.yaml) e ajuste as pastas e o `user` (o dono das músicas; `id -u` e `id -g` mostram os números).
2. Crie a pasta dos dados com esse mesmo dono: `mkdir data && chown 1000:1000 data`.
3. Rode `docker compose up -d`. No TrueNAS: **Apps → Discover → Custom App → Install via YAML**, com caminhos completos em `volumes`.
4. Pela rede local, abra `http://IP-DO-SERVIDOR:8767`, crie a conta e guarde o **código de recuperação**, que aparece uma única vez.

Para construir a imagem a partir do código, na raiz do repositório: `docker build -t tagwise -f server/Dockerfile .`

## Variáveis

| Variável | Para quê |
|---|---|
| `TAGWISE_ROOTS` | pastas que o app pode ver, separadas por `:` |
| `TAGWISE_HOSTS` | endereços aceitos, separados por vírgula (ex.: `192.168.1.50:8767,tagwise.example.com`) |
| `TAGWISE_COUNTRY` | país da loja do iTunes nas pesquisas, com 2 letras (ex.: `US`, `PT`); padrão `BR` |
| `TAGWISE_DATA` | pasta dos dados (banco, configurações); padrão `/data` |
| `TAGWISE_PASSWORD` | só para quem vem da versão 1.2.0: senha antiga do painel, usada para criar a conta |
| `TAGWISE_SERVER=1` | liga o modo servidor (já vem na imagem) |

## Organização automática

Em **Configurações → Organização automática**, escolha a pasta vigiada e a biblioteca. O que o Tagwise identifica com certeza vai para a biblioteca; o resto vai para `_Revisar`.

Se a pasta vigiada fica dentro da pasta de outro app, monte a pasta de cima: alguns apps apagam subpastas vazias, e um volume montado direto nela deixaria de funcionar. Veja também [Usando com o Aurral](https://github.com/DeleONwd94/tagwise-releases/blob/main/docs/USANDO-COM-AURRAL.md).

## Segurança

- Use na rede local ou por VPN (WireGuard, Tailscale). O painel move e regrava arquivos, então evite deixá-lo aberto na internet.
- **Crie a conta logo depois de instalar.** Enquanto ela não existe, quem estiver na rede local pode criá-la. Atrás de um proxy ou do Docker, um acesso de fora pode parecer local.
- 5 senhas erradas do mesmo IP em 5 minutos bloqueiam esse IP por 5 minutos; 20 no total bloqueiam o login de todos por 5 minutos. O `X-Forwarded-For` é ignorado, porque pode ser falsificado: atrás de um proxy, o IP contado é o do proxy.

## Conta e acesso

- **Perfil** (Configurações → Perfil): trocar nome, usuário e senha, gerar outro código de recuperação e sair dos outros aparelhos.
- **Esqueci a senha:** na tela de login, use o usuário e o código de recuperação. O código vale uma vez e gera outro.
- **Último recurso:** apague o `account.json` da pasta de dados e crie a conta de novo.
- **`account.json` ilegível:** o servidor responde 503 a tudo até você corrigir ou apagar o arquivo; ele nunca recria a conta sozinho.
- **Vindo da 1.2.0 com `TAGWISE_PASSWORD`:** entre com o usuário `admin` e a senha antiga. Isso cria a conta e a variável deixa de ser usada.
