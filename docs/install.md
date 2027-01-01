# Installing the games server

> **For digital preservation only.** Copies of media you own, at home. It's not an online service, a store or a subscription, and the project neither has nor suggests servers.

The server runs on your computer and shows Xtreme360 the copies of **your own** games. On the console you **download**
them or, if you turn it on here, **play over the network**, with nothing downloaded. It needs Python 3.10 or later, and Git to get the project.

## Windows (PowerShell)

```powershell
winget install Python.Python.3.13 Git.Git
```

Close PowerShell and open it again, and then:

```powershell
git clone https://github.com/Open-Xtreme-360/open-xtreme360-server
cd open-xtreme360-server
python xtreme360_server.py "D:\Xbox 360"
```

If Windows asks about the firewall, allow **private networks**.

## Linux

```bash
git clone https://github.com/Open-Xtreme-360/open-xtreme360-server
cd open-xtreme360-server
python3 xtreme360_server.py "/mnt/data/Xbox 360"
```

With a firewall, open the port: `sudo ufw allow 8360/tcp` on Ubuntu, `sudo firewall-cmd --add-port=8360/tcp --permanent` and
`sudo firewall-cmd --reload` on Fedora.

## The folder

`"D:\Xbox 360"` and `"/mnt/data/Xbox 360"` are examples: use any. The server makes what's missing in it and remembers the choice:
**the next time, `python xtreme360_server.py` is enough**. To change it, say another folder. Ctrl+C ends it.

| Where | What to put there |
|---|---|
| `Games` | The game's `.iso`, just as it is, the folder with its `default.xex`, a `.zip`, `.7z` or `.rar` with either, or GOD and XBLA files |
| `Roms` | Other consoles' games, loose. The server tells the system by the file: `.gba`, `.sfc`, `.nes`… |
| `Content/0000000000000000` | GOD and XBLA games |
| `Covers` | Your images, with the game's code: `12345678.jpg`, `12345678-wide.jpg` |

**An `.iso` needs no extracting.** The server reads inside it and hands over the files; only the game's folders reach the console,
never the `.iso`. Your file stays on the computer, with no second copy.

**Archives are unpacked by themselves**, also those in parts, to the `Unpacked` folder beside them. After that you can delete the
archive. For `.7z` and `.rar`, install 7-Zip first (`winget install 7zip.7zip`) or, on Linux, `unar`.

**A game of two discs:** put them all in a folder with the game's name. If one of them only installs data, they
become one game, and the data goes to its place on the hard drive. Those have to be downloaded, as they don't play over the network, and need an Xtreme360 newer than 0.0.4.

A `.zip`, or a loose `.bin`, doesn't tell its console: put it in `Roms/PS1`, `Roms/Mega Drive`…

## Playing over the network

**Experimental.** It may be slow, and may still freeze the console: then turn it off by its button. Downloading the game has neither problem.

It comes **turned off**. To turn it on, start the server once like this:

```
python xtreme360_server.py --streaming on
```

It remembers the choice, and `--streaming off` turns it off. Xtreme360 shows **Play over the network** only when the server allows
it. It's for Xbox 360 games.

## In Xtreme360

**Settings, General, Game servers, Add server**, and type the address the server showed, such as `192.168.0.10:8360`. The games show
dimmed in **Games**. Press **A** on one:

- **Play over the network**, if it's on, opens it with no download first. What the game reads stays on the console's hard drive, and the rest
  comes while you play, so loading is fast from the second time on. For the first, a cable is best. Saving works as always, and
  the space is given back by itself when another game needs it.
- **Download** installs it on the console.
- For other consoles' games, **Play** downloads to the right folder and opens it.

## Starting by itself on Linux

```bash
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/xtreme360-server.service <<END
[Service]
ExecStart=/usr/bin/python3 "$PWD/xtreme360_server.py"
Restart=on-failure

[Install]
WantedBy=default.target
END
systemctl --user enable --now xtreme360-server
```

Run it in the server's folder, after choosing the games' folder once.

## If something doesn't show

- **No "Play over the network":** turn it on with `--streaming on`, restart the server and open **Games** again.
- **No answer:** are the console and the computer on the same network? Does the firewall let port 8360 through?
- **A game isn't listed:** the server says why on its own screen. A big new `.iso` takes some seconds to be read, and an
  archive some minutes.
- **The port is taken:** `--port 8361`. **With a password:** `--password 1234`.
