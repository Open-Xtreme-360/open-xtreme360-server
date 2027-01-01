# Instalar o servidor de jogos

> **Só para preservação digital.** Cópias de mídias suas, em casa. Não é serviço online, loja nem assinatura, e o projeto não tem nem sugere servidores.

O servidor fica no seu computador e mostra ao Xtreme360 as cópias dos **seus** jogos. No console você **baixa** ou, se ligar
isso no servidor, **joga pela rede**, sem baixar. Precisa de Linux, do Python 3.10 ou mais novo e, para baixar o projeto, do Git.

## Instalar

```bash
git clone https://github.com/Open-Xtreme-360/open-xtreme360-server
cd open-xtreme360-server
sudo ./install.sh "/mnt/dados/Xbox 360"
```

Use a pasta dos seus jogos: o que faltar nela é criado. O servidor vira o serviço `xtreme-server`, inicia com o computador e
mostra o endereço para digitar no console.

| | |
|---|---|
| Configurar | `sudo nano /etc/xtreme360/server.conf`, depois `sudo systemctl restart xtreme-server` |
| Ver como está | `systemctl status xtreme-server` |
| Ver o que ele diz | `journalctl -fu xtreme-server` |
| Versão mais nova | `git pull`, depois `sudo ./install.sh` |
| Remover | `sudo ./install.sh --remove` mantém seus jogos e a configuração |

| No `server.conf` | |
|---|---|
| `folder` | Onde ficam seus jogos |
| `name` | O nome que aparece no launcher |
| `streaming` | `on` oferece **Jogar pela rede** |
| `clean` | `on` apaga cada compactado depois de extraído e com o jogo pronto |
| `port` | 8360. Se mudar, libere a nova no firewall também |
| `password` | Pedida a quem se conecta |

## O firewall

Só a sua rede de casa precisa entrar. Descubra a sua com `ip route | grep src`, e use no lugar de `192.168.0.0/24`.

```bash
# ufw: Ubuntu, Mint, Debian
sudo ufw allow from 192.168.0.0/24 to any port 8360 proto tcp comment 'Xtreme360 Server'
sudo ufw status

# firewalld: Fedora
sudo firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=192.168.0.0/24 port port=8360 protocol=tcp accept'
sudo firewall-cmd --reload
```

Para ver se responde, abra `http://192.168.0.10:8360/games.json` no celular, com o endereço do computador. Para fechar de novo: a mesma linha
do `ufw`, com `delete` depois de `ufw`. Nunca abra essa porta no roteador.

## Jogos novos

Ponha o jogo em `Games`, do jeito que veio, e rode:

```bash
xtreme-prepare
```

Ele extrai o que está compactado, confere os jogos, **apaga os compactados que extraiu** e deixa tudo pronto para jogar ou baixar. `xtreme-prepare --keep` não
apaga nada. O `.iso` nunca é apagado, porque é lido como está.

Esqueceu? O jogo aparece no console do mesmo jeito, e é preparado quando você o escolhe. Essa primeira vez demora mais: o console diz que está
sem rede e tenta de novo sozinho, até ficar pronto.

## A pasta

| Onde | O que pôr |
|---|---|
| `Games` | Qualquer um dos tipos abaixo, soltos ou em pastas |
| `Roms` | Jogos de outros consoles, soltos. O servidor acha o sistema pelo arquivo: `.gba`, `.sfc`, `.nes`… |
| `Content/0000000000000000` | Jogos GOD e XBLA |
| `Covers` | Suas imagens, com o código do jogo: `12345678.jpg`, `12345678-wide.jpg` |

| O jogo pode ser | |
|---|---|
| `.iso`, `.xiso`, `.img` | A imagem do disco, também cortada em pedaços: `.iso.001`, ou `.1.iso` e `.2.iso` |
| `.zar`, `.cso` | Uma imagem compactada, lida como está |
| Uma pasta | Com o `default.xex` dentro |
| GOD e XBLA | Os arquivos como vêm, com a pasta `.data` |
| `.zip`, `.7z`, `.rar` | Com qualquer um desses dentro, também em partes |

**O `.iso` não precisa ser extraído.** O servidor lê de dentro dele e entrega os arquivos prontos; no console só chegam as
pastas do jogo, nunca o `.iso`. O seu arquivo continua no computador, sem cópia dobrada.

**Compactados são extraídos** para a pasta `Unpacked` ao lado. Para `.7z` e `.rar`, instale antes o 7-Zip ou o `unar`:
`sudo apt install 7zip` ou `sudo dnf install 7zip`.

**Jogo de dois discos:** ponha todos em uma pasta com o nome do jogo. Se um deles só instala dados, tudo vira
um jogo só, e os dados vão para o lugar certo do HD. Esses precisam ser baixados, pois não jogam pela rede, e pedem um Xtreme360 mais novo que o 0.0.4.

Um `.zip`, ou um `.bin` solto, não diz de que console é: ponha em `Roms/PS1`, `Roms/Mega Drive`…

## Jogar pela rede

**Experimental.** Pode ficar lento, e ainda pode travar o console: nesse caso, desligue pelo botão. Baixar o jogo não tem nenhum dos dois problemas.

Vem **desligado**. Para ligar, escreva `streaming = on` em
`/etc/xtreme360/server.conf` e rode `sudo systemctl restart xtreme-server`. O Xtreme360 só mostra **Jogar pela rede** quando o servidor permite. Vale para
jogos de Xbox 360.

## No Xtreme360

**Ajustes, Geral, Servidores de jogos, Adicionar servidor**, e digite o endereço que o servidor mostrou, como `192.168.0.10:8360`. Os
jogos aparecem apagados na aba **Jogos**. Aperte **A** em um deles:

- **Jogar pela rede**, se estiver ligado, abre sem baixar antes. O que o jogo lê fica guardado no HD do console, e o resto chega enquanto você joga:
  os carregamentos ficam rápidos a partir da segunda vez. Na primeira, prefira o cabo. Salvar funciona como sempre, e o espaço é
  liberado sozinho quando outro jogo precisar.
- **Baixar** instala no console.
- Em jogos de outros consoles, **Jogar** baixa para a pasta certa e abre.

## Se não aparecer

- **Falta "Jogar pela rede":** escreva `streaming = on` no `server.conf`, reinicie o serviço e abra a aba **Jogos** de novo.
- **Sem resposta:** o console e o computador estão na mesma rede? O firewall deixa a porta 8360?
- **Um jogo não está na lista:** o servidor diz o motivo: `journalctl -u xtreme-server`. Um `.iso` grande e novo leva alguns segundos para ser lido, e
  um compactado, alguns minutos.
- **Porta ocupada:** mude `port` no `server.conf`.
