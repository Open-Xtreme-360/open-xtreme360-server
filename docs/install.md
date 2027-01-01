# Installing the games server

> **For digital preservation only.** Copies of media you own, at home. It's not an online service, a store or a subscription, and the project neither has nor suggests servers.

The server runs on your computer and shows Xtreme360 the copies of **your own** games. On the console you **download**
them or, if you turn it on here, **play over the network**, with nothing downloaded. It needs Linux, Python 3.10 or later, and Git to get the project.

## Installing it

```bash
git clone https://github.com/Open-Xtreme-360/open-xtreme360-server
cd open-xtreme360-server
sudo ./install.sh "/mnt/data/Xbox 360"
```

Use your games' folder: what's missing in it is made. The server becomes the service `xtreme-server`, starts with the computer
and shows the address to type on the console.

| | |
|---|---|
| Settings | `sudo nano /etc/xtreme360/server.conf`, then `sudo systemctl restart xtreme-server` |
| How it's doing | `systemctl status xtreme-server` |
| What it says | `journalctl -fu xtreme-server` |
| Newer version | `git pull`, then `sudo ./install.sh` |
| Take it out | `sudo ./install.sh --remove` keeps your games and settings |

| In `server.conf` | |
|---|---|
| `folder` | Where your games are |
| `name` | What the launcher shows |
| `streaming` | `on` offers **Play over the network** |
| `clean` | `on` deletes each archive once its game is unpacked and ready |
| `port` | 8360. After a change, open it in the firewall too |
| `password` | Asked of whoever connects |

## The firewall

Only your home network needs to get in. Find yours with `ip route | grep src`, and use it in place of `192.168.0.0/24`.

```bash
# ufw: Ubuntu, Mint, Debian
sudo ufw allow from 192.168.0.0/24 to any port 8360 proto tcp comment 'Xtreme360 Server'
sudo ufw status

# firewalld: Fedora
sudo firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=192.168.0.0/24 port port=8360 protocol=tcp accept'
sudo firewall-cmd --reload
```

To see if it answers, open `http://192.168.0.10:8360/games.json` on your phone, with the computer's address. To close it again: the same `ufw`
line with `delete` after `ufw`. Never open this port in your router.

## New games

Put the game in `Games`, as it came, and run:

```bash
xtreme-prepare
```

It unpacks what's packed, checks the games, **deletes the archives it unpacked** and leaves all ready to play or download. `xtreme-prepare --keep` deletes
nothing. An `.iso` is never deleted, as it's read as it is.

Forgot it? The game shows on the console anyway, and is made ready when you choose it. That first time takes longer: the console says there's no
network and tries again by itself until it's ready.

## The folder

| Where | What to put there |
|---|---|
| `Games` | Any of the kinds below, loose or in folders |
| `Roms` | Other consoles' games, loose. The server tells the system by the file: `.gba`, `.sfc`, `.nes`… |
| `Content/0000000000000000` | GOD and XBLA games |
| `Covers` | Your images, with the game's code: `12345678.jpg`, `12345678-wide.jpg` |

| A game can be | |
|---|---|
| `.iso`, `.xiso`, `.img` | A disc's image, also cut in pieces: `.iso.001`, or `.1.iso` and `.2.iso` |
| `.zar`, `.cso` | A compressed image, read as it is |
| A folder | With the `default.xex` in it |
| GOD and XBLA | The files as they come, with their `.data` folder |
| `.zip`, `.7z`, `.rar` | With any of these inside, also in parts |

**An `.iso` needs no extracting.** The server reads inside it and hands over the files; only the game's folders reach the console,
never the `.iso`. Your file stays on the computer, with no second copy.

**Archives are unpacked** to the `Unpacked` folder beside them. For `.7z` and `.rar`, install 7-Zip or `unar` first:
`sudo apt install 7zip` or `sudo dnf install 7zip`.

**A game of two discs:** put them all in a folder with the game's name. If one of them only installs data, they
become one game, and the data goes to its place on the hard drive. Those have to be downloaded, as they don't play over the network, and need an Xtreme360 newer than 0.0.4.

A `.zip`, or a loose `.bin`, doesn't tell its console: put it in `Roms/PS1`, `Roms/Mega Drive`…

## Playing over the network

**Experimental.** It may be slow, and may still freeze the console: then turn it off by its button. Downloading the game has neither problem.

It comes **turned off**. To turn it on, write `streaming = on` in
`/etc/xtreme360/server.conf` and run `sudo systemctl restart xtreme-server`. Xtreme360 shows **Play over the network** only when the server allows
it. It's for Xbox 360 games.

## In Xtreme360

**Settings, General, Game servers, Add server**, and type the address the server showed, such as `192.168.0.10:8360`. The games show
dimmed in **Games**. Press **A** on one:

- **Play over the network**, if it's on, opens it with no download first. What the game reads stays on the console's hard drive, and the rest
  comes while you play, so loading is fast from the second time on. For the first, a cable is best. Saving works as always, and
  the space is given back by itself when another game needs it.
- **Download** installs it on the console.
- For other consoles' games, **Play** downloads to the right folder and opens it.

## If something doesn't show

- **No "Play over the network":** write `streaming = on` in `server.conf`, restart the service and open **Games** again.
- **No answer:** are the console and the computer on the same network? Does the firewall let port 8360 through?
- **A game isn't listed:** the server says why: `journalctl -u xtreme-server`. A big new `.iso` takes some seconds to be read, and an
  archive some minutes.
- **The port is taken:** change `port` in `server.conf`.
