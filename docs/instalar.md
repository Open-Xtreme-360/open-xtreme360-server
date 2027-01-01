# Instalar o servidor de jogos

> **Só para preservação digital.** Cópias de mídias suas, em casa. Não é serviço online, loja nem assinatura, e o projeto não tem nem sugere servidores.

O servidor fica no seu computador e mostra ao Xtreme360 as cópias dos **seus** jogos. No console você **baixa** ou, se ligar
isso no servidor, **joga pela rede**, sem baixar. Precisa do Python 3.10 ou mais novo e, para baixar o projeto, do Git.

## Windows (PowerShell)

```powershell
winget install Python.Python.3.13 Git.Git
```

Feche e abra o PowerShell, e então:

```powershell
git clone https://github.com/Open-Xtreme-360/open-xtreme360-server
cd open-xtreme360-server
python xtreme360_server.py "D:\Xbox 360"
```

Se o Windows perguntar sobre o firewall, permita em **redes privadas**.

## Linux

```bash
git clone https://github.com/Open-Xtreme-360/open-xtreme360-server
cd open-xtreme360-server
python3 xtreme360_server.py "/mnt/dados/Xbox 360"
```

Com firewall, libere a porta: `sudo ufw allow 8360/tcp` no Ubuntu, `sudo firewall-cmd --add-port=8360/tcp --permanent` e
`sudo firewall-cmd --reload` no Fedora.

## A pasta

`"D:\Xbox 360"` e `"/mnt/dados/Xbox 360"` são exemplos: use a que quiser. O servidor cria o que falta dentro dela e guarda a
escolha: **da próxima vez, basta `python xtreme360_server.py`**. Para trocar, diga outra pasta. Ctrl+C encerra.

| Onde | O que pôr |
|---|---|
| `Games` | O `.iso` do jogo, do jeito que está, a pasta com o `default.xex`, um `.zip`, `.7z` ou `.rar` com um deles, ou arquivos GOD e XBLA |
| `Roms` | Jogos de outros consoles, soltos. O servidor acha o sistema pelo arquivo: `.gba`, `.sfc`, `.nes`… |
| `Content/0000000000000000` | Jogos GOD e XBLA |
| `Covers` | Suas imagens, com o código do jogo: `12345678.jpg`, `12345678-wide.jpg` |

**O `.iso` não precisa ser extraído.** O servidor lê de dentro dele e entrega os arquivos prontos; no console só chegam as
pastas do jogo, nunca o `.iso`. O seu arquivo continua no computador, sem cópia dobrada.

**Compactados são extraídos sozinhos**, também os divididos em partes, para a pasta `Unpacked` ao lado. Depois disso, pode apagar o
compactado. Para `.7z` e `.rar`, instale antes o 7-Zip (`winget install 7zip.7zip`) ou, no Linux, o `unar`.

**Jogo de dois discos:** ponha todos em uma pasta com o nome do jogo. Se um deles só instala dados, tudo vira
um jogo só, e os dados vão para o lugar certo do HD. Esses precisam ser baixados, pois não jogam pela rede, e pedem um Xtreme360 mais novo que o 0.0.4.

Um `.zip`, ou um `.bin` solto, não diz de que console é: ponha em `Roms/PS1`, `Roms/Mega Drive`…

## Jogar pela rede

**Experimental.** Pode ficar lento, e ainda pode travar o console: nesse caso, desligue pelo botão. Baixar o jogo não tem nenhum dos dois problemas.

Vem **desligado**. Para ligar, inicie o servidor uma vez assim:

```
python xtreme360_server.py --streaming on
```

Ele guarda a escolha, e `--streaming off` desliga. O Xtreme360 só mostra **Jogar pela rede** quando o servidor permite. Vale para
jogos de Xbox 360.

## No Xtreme360

**Ajustes, Geral, Servidores de jogos, Adicionar servidor**, e digite o endereço que o servidor mostrou, como `192.168.0.10:8360`. Os
jogos aparecem apagados na aba **Jogos**. Aperte **A** em um deles:

- **Jogar pela rede**, se estiver ligado, abre sem baixar antes. O que o jogo lê fica guardado no HD do console, e o resto chega enquanto você joga:
  os carregamentos ficam rápidos a partir da segunda vez. Na primeira, prefira o cabo. Salvar funciona como sempre, e o espaço é
  liberado sozinho quando outro jogo precisar.
- **Baixar** instala no console.
- Em jogos de outros consoles, **Jogar** baixa para a pasta certa e abre.

## Abrir sozinho no Linux

```bash
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/xtreme360-server.service <<FIM
[Service]
ExecStart=/usr/bin/python3 "$PWD/xtreme360_server.py"
Restart=on-failure

[Install]
WantedBy=default.target
FIM
systemctl --user enable --now xtreme360-server
```

Rode na pasta do servidor, depois de ter escolhido a pasta dos jogos uma vez.

## Se não aparecer

- **Falta "Jogar pela rede":** ligue com `--streaming on`, reinicie o servidor e abra a aba **Jogos** de novo.
- **Sem resposta:** o console e o computador estão na mesma rede? O firewall deixa a porta 8360?
- **Um jogo não está na lista:** o servidor diz o motivo na tela dele. Um `.iso` grande e novo leva alguns segundos para ser lido, e
  um compactado, alguns minutos.
- **Porta ocupada:** `--port 8361`. **Com senha:** `--password 1234`.
