# Xtreme360 Server

Shares copies of your own games from your computer, for [Xtreme360](https://github.com/Open-Xtreme-360/open-xtreme360) to play
over the network or install on your Xbox 360. One file, and nothing to install but Python 3.10 or later.

*Compartilha cópias dos seus próprios jogos, para o Xtreme360 jogar pela rede ou instalar no seu Xbox 360. Um arquivo só, e você só precisa do
Python 3.10 ou mais novo.*

**[Step by step guide](docs/install.md) · [Guia passo a passo](docs/instalar.md)** (Windows, Linux)

1. **Put your games in a folder / Ponha os jogos em uma pasta**

   | | |
   |---|---|
   | `Games/` | `.iso` files, or folders with a `default.xex` / Arquivos `.iso`, ou pastas com `default.xex` |
   | `Content/0000000000000000/<title>/<type>/<file>` | GOD, XBLA |
   | `Roms/` | Games for emulators, loose / Jogos para emuladores, soltos |
   | `Covers/<title>.jpg` | Your own images, such as `45410830.jpg`, `45410830-wide.jpg` or `uCity.png` / Imagens suas |

2. **Share it / Compartilhe**

   ```bash
   python3 xtreme360_server.py my-games
   ```

3. **In Xtreme360 / No Xtreme360:** Settings, General, Add server / Ajustes, Geral, Adicionar servidor.
   Type the address it shows / Digite o endereço que aparecer. Covers go there too / As capas também ficam ali.

| Option | |
|---|---|
| `--password 1234` | Asked of whoever connects / Pedida a quem se conecta |
| `--name "My shelf"` | What the launcher shows / O nome no launcher |
| `--index-only` | Only writes the lists, for another web server / Só grava as listas, para outro servidor web |

It shares only the games it lists, and nothing else in the folder. At home, the password isn't encrypted: don't open this to
the internet. / Só os jogos listados são compartilhados. A senha não é cifrada: não abra isto para a internet.

**For copies of games you own.** The project neither has nor suggests servers. / **Para cópias de jogos que são seus.** O
projeto não tem nem sugere servidores.

[The format, and a checker](https://open-xtreme-360.github.io/open-xtreme360/server/) · Tests: `python3 tests/test_server.py` · GPL-3.0 or later

Not affiliated with Microsoft; Xbox is its trademark. / Sem vínculo com a Microsoft; Xbox é marca dela.
