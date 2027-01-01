# Xtreme360 Server

Shares copies of your own games from your computer, for [Xtreme360](https://github.com/Open-Xtreme-360/open-xtreme360) to
install on your Xbox 360 or, if you turn it on, play over the network. One file, and nothing to install but Python 3.10 or later (and [7-Zip](https://7-zip.org) or `unar` for `.7z` and `.rar`).

*Compartilha cópias dos seus próprios jogos, para o Xtreme360 instalar no seu Xbox 360 ou, se você ligar,
jogar pela rede. Um arquivo só, e você só precisa do Python 3.10 ou mais novo (e do 7-Zip ou `unar` para `.7z` e `.rar`).*

> **For digital preservation only.** Copies of media you own, at home. It's not an online service, a store or a subscription, and the project neither has nor suggests servers.
>
> **Só para preservação digital.** Cópias de mídias suas, em casa. Não é serviço online, loja nem assinatura, e o projeto não tem nem sugere servidores.

**[Step by step guide](docs/install.md) · [Guia passo a passo](docs/instalar.md)**

1. **Put your games in a folder / Ponha os jogos em uma pasta**

   | | |
   |---|---|
   | `Games/` | `.iso` (whole or cut), `.zar`, `.cso`, `.zip`, `.7z`, `.rar`, GOD and XBLA files, or folders with a `default.xex` / `.iso` (inteiro ou em pedaços), `.zar`, `.cso`, `.zip`, `.7z`, `.rar`, GOD e XBLA, ou pastas com `default.xex` |
   | `Content/0000000000000000/<title>/<type>/<file>` | GOD, XBLA |
   | `Roms/` | Games for emulators, loose / Jogos para emuladores, soltos |
   | `Covers/<title>.jpg` | Your own images, such as `12345678.jpg`, `12345678-wide.jpg` or `uCity.png` / Imagens suas |

2. **Install it on Linux, as a service / Instale no Linux, como serviço**

   ```bash
   sudo ./install.sh "/mnt/data/Xbox 360"
   ```

3. **In Xtreme360 / No Xtreme360:** Settings, General, Game servers / Ajustes, Geral, Servidores de jogos.
   Type the address it shows, and your games show in **Games**, with their covers. / Digite o endereço que aparecer, e seus jogos
   aparecem em **Jogos**, com as capas.

**New games / Jogos novos:** put them in `Games` and run `xtreme-prepare`. It unpacks, checks and **deletes the archives it unpacked**;
`--keep` deletes nothing. Forgot it? The game is made ready when you choose it on the console. / Ponha em `Games` e rode
`xtreme-prepare`. Ele extrai, confere e **apaga os compactados que extraiu**; com `--keep`, não apaga nada. Esqueceu? O jogo é
preparado quando você o escolhe no console.

| | |
|---|---|
| `sudo nano /etc/xtreme360/server.conf` | Folder, playing over the network, port, password / Pasta, jogar pela rede, porta, senha |
| `sudo systemctl restart xtreme-server` | After changing it / Depois de mudar |
| `journalctl -fu xtreme-server` | What it's doing / O que ele está fazendo |
| `sudo ufw allow from 192.168.0.0/24 to any port 8360 proto tcp` | Lets your home network in; change it to yours / Libera a sua rede de casa; troque pela sua |
| `python3 xtreme360_server.py my-games` | Only tries it, with nothing installed / Só experimenta, sem instalar |

## Playing over the network / Jogar pela rede

Experimental: **it may be slow, and may still freeze the console**, which you then turn off by its button. With `streaming = on`, Xtreme360 offers **Play over the network**. What the game reads stays on the console's hard drive, so each
piece comes over the network only once. / Com `streaming = on`, o Xtreme360 oferece **Jogar pela rede**. O que o jogo lê fica no
HD do console, e cada pedaço só vem pela rede uma vez.

```mermaid
flowchart TD
    read["The game reads a piece<br/>O jogo lê um pedaço"] --> kept{"On the hard drive?<br/>Está no HD?"}
    kept -- "yes / sim" --> good{"Intact?<br/>Está íntegro?"}
    good -- "yes / sim" --> game["Goes to the game, at the drive's speed<br/>Vai para o jogo, na velocidade do HD"]
    good -- "no / não" --> server["Comes from this server<br/>Vem deste servidor"]
    kept -- "no / não" --> server
    server --> first["Goes to the game<br/>Vai para o jogo"]
    server --> save["Stays on the hard drive<br/>Fica no HD"]
    quiet["Nothing read for half a second<br/>Meio segundo sem leituras"] --> rest["The next missing piece is brought<br/>Busca o próximo pedaço que falta"]
    rest --> server
```

- **The first time / Na primeira vez:** it depends on your network, and a cable is best. / Depende da sua rede, e o cabo é melhor.
- **From then on / Depois:** what's kept loads from the hard drive. This server still has to be on for the game to open. / O que foi
  guardado carrega do HD. Este servidor ainda precisa estar ligado para o jogo abrir.
- **Space / Espaço:** 2 GB stay free; when it's short, the games opened longest ago leave the cache. / Ficam 2 GB livres; se
  faltar espaço, saem do cache os jogos abertos há mais tempo.

It shares only the games it lists, and nothing else in the folder. At home, the password isn't encrypted: don't open this to
the internet. / Só os jogos listados são compartilhados. A senha não é cifrada: não abra isto para a internet.

[The format, and a checker](https://open-xtreme-360.github.io/open-xtreme360/server/) · Tests: `python3 tests/test_server.py` · GPL-3.0 or later

An independent project, not affiliated with the console's maker. Trademarks belong to their owners. / Projeto independente, sem vínculo com a fabricante do console. As marcas são dos seus donos. [Terms and privacy](https://open-xtreme-360.github.io/open-xtreme360/legal/) / [Termos e privacidade](https://open-xtreme-360.github.io/open-xtreme360/legal/)
