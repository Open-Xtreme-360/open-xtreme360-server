#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Shares a folder with copies of your own games with your Xbox 360, where Xtreme360 installs them.

The folder is laid out as the console's hard drive is:

    Games/<name>.iso                                 a disc's image, shared as the folder that's inside it
    Games/<name>/default.xex                         a game in a folder
    Content/0000000000000000/<title>/<type>/<file>   a Games on Demand or Arcade package
    Roms/                                            other consoles' games, in a folder for each system or not
    Covers/<title>.jpg                               your own images, by title ID or a ROM's name

It writes games.json and .xtreme360/ there, and changes nothing else. With --index-only any other web server can share the
same folder, but for what isn't there as the console wants it: images, and ROMs out of place.
"""
import argparse
import base64
import hashlib
import hmac
import http.server
import io
import json
import os
import re
import socket
import struct
import sys
import threading
import time
import unicodedata
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

FORMAT = "xtreme360-games-1"
BLOCK = 4 * 1024 * 1024
FILE_MAX = 0xFFFFFFFF  # the console's file system's
NAME_MAX = 42
GAMES_MAX, FILES_MAX = 10000, 20000  # what the console reads
LISTS = ".xtreme360"
IMAGES = {".jpg", ".png"}
PACKAGE_KINDS = {"00004000", "00005000", "00007000", "000D0000"}
# Each system's folder, and its games' extensions.
SYSTEMS = {"NES": "nes unf unif", "GB": "gb dmg", "GBC": "gbc", "GBA": "gba", "SNES": "sfc smc", "Mega Drive": "md gen",
           "PS1": "cue m3u chd pbp"}
ROMS = {extension: system for system, extensions in SYSTEMS.items() for extension in extensions.split()}
# What people call those folders. What's in any other goes to its system's.
SYSTEM_FOLDERS = {name.lower() for name in SYSTEMS} | {
    "famicom", "nintendo", "super nintendo", "super nes", "super famicom", "game boy", "gameboy", "game boy color", "game boy advance",
    "megadrive", "genesis", "sega genesis", "sega mega drive", "psx", "playstation", "playstation 1"}
SECTOR = 2048
DISC_STARTS = (0, 0xFD90000, 0x2080000, 0x18300000)  # where the game's part of a disc's image may begin
DISC_MAGIC = b"MICROSOFT*XBOX*MEDIA"
RESCAN_SECONDS = 5
WAIT_SECONDS = 1.5  # for that, before the list is answered as it was


def is_name(name):
    """Whether the console takes it as a file's name."""
    return (0 < len(name) <= NAME_MAX and name[0] != " " and name[-1] not in " ."
            and all(" " <= c < "\x7f" and c not in '<>:"/\\|?*+,;=' for c in name))


def name_for_console(name, taken=()):
    """The closest name it does take, and that isn't among those taken."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    stem, dot, extension = plain.rpartition(".")
    if not dot or len(extension) > 5:
        stem, extension = plain, ""
    stem = " ".join(re.sub(r'[^ -~]|[<>:"/\\|?*+,;=]', " ", stem).split()) or "Game"
    extension = dot and extension and "." + extension
    for number in range(1, 1000):
        mark = f" {number}" if number > 1 else ""
        whole = stem[:NAME_MAX - len(extension) - len(mark)].rstrip(" .") + mark + extension
        if whole.lower() not in taken:
            return whole
    return name


class Part(NamedTuple):
    """Where a file's bytes are: a whole file, a piece of a disc's image, or a text of its own."""
    path: Path
    start: int = 0
    size: int | None = None  # all of it
    text: bytes | None = None

    def length(self):
        return len(self.text) if self.text is not None else self.path.stat().st_size if self.size is None else self.size

    def open(self):
        return io.BytesIO(self.text) if self.text is not None else open(self.path, "rb")

    def read(self, count):
        with self.open() as file:
            file.seek(self.start)
            return file.read(min(count, self.length()))


def disc_files(image):
    """The files in an Xbox 360 disc's image, each with where it starts and its size. None if it isn't one, or not whole yet."""
    total = image.stat().st_size
    with open(image, "rb") as file:
        def read(at, count):
            file.seek(at)
            return file.read(count)

        for base in DISC_STARTS:
            header = read(base + 32 * SECTOR, 28)
            if header[:20] == DISC_MAGIC and len(header) == 28:
                break
        else:
            return None
        found = []
        folders = [("", *struct.unpack("<II", header[20:28]))]
        seen = set()
        while folders:
            folder, sector, size = folders.pop()
            if sector in seen or size > 16 * 1024 * 1024:
                continue
            seen.add(sector)
            table = read(base + sector * SECTOR, size)
            places, been = [0], set()
            while places:
                at = places.pop()
                if at in been or at + 14 > len(table):
                    continue
                been.add(at)
                left, right, start, length, kind, name_length = struct.unpack_from("<HHIIBB", table, at)
                if left == 0xFFFF:
                    continue
                places += [place * 4 for place in (left, right) if place]
                name = table[at + 14:at + 14 + name_length].decode("latin-1")
                # The console's own update, which has no use outside a disc.
                if not name or (not folder and name.lower() == "$systemupdate"):
                    continue
                if kind & 0x10:
                    if length:
                        folders.append((folder + name + "/", start, length))
                elif base + start * SECTOR + length > total:
                    return None
                else:
                    found.append((folder + name, base + start * SECTOR, length))
    return found if len(found) <= FILES_MAX else None


def files_under(folder):
    return sorted(Path(where, name) for where, _, names in os.walk(folder) for name in names if not name.startswith("."))


def names_in(path):
    """A CD's .cue names its tracks, and an .m3u its discs."""
    text = path.read_text("utf-8", "replace")
    if path.suffix.lower() == ".m3u":
        return [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]
    return [a or b for a, b in re.findall(r'^\s*FILE\s+(?:"([^"]+)"|(\S+))', text, re.M | re.I)]


def named_files(path):
    """Those that are there, and the ones they name."""
    found = []
    for name in names_in(path):
        part = path.parent / name
        if part.parent == path.parent and part.is_file() and part != path:
            found += named_files(part) if part.suffix.lower() == ".cue" else []
            found.append(part)
    return found


def renamed(path, names):
    """A .cue or .m3u whose files the console calls something else says so."""
    there = {name: names[name] for name in names_in(path) if names.get(name, name) != name}
    if not there:
        return Part(path)
    text = path.read_text("utf-8", "replace")
    for name, new in sorted(there.items(), key=lambda one: -len(one[0])):
        text = text.replace(f'"{name}"', f'"{new}"') if path.suffix.lower() == ".cue" and f'"{name}"' in text else text.replace(name, new)
    return Part(path, text=text.encode())


def package_name(path):
    """As its maker wrote it in the package's header, which is where the console reads it from."""
    with open(path, "rb") as file:
        header = file.read(0x511)
    if header[:4] not in (b"CON ", b"LIVE", b"PIRS"):
        return None
    return header[0x411:0x511].decode("utf-16-be", "replace").split("\0")[0].strip() or path.name


def title_id(path, main):
    """An Xbox 360 game's, for its cover: from a package's folder, or from its program's header."""
    folders = path.split("/")
    if folders[0] == "Content":
        return folders[2].upper()
    header = main.read(0x10000)
    if header[:4] != b"XEX2" or len(header) < 0x18:
        return None
    for at in range(0x18, min(0x18 + 8 * int.from_bytes(header[0x14:0x18], "big"), len(header) - 7), 8):
        key, value = (int.from_bytes(header[i:i + 4], "big") for i in (at, at + 4))
        if key == 0x00040006 and value + 16 <= len(header):
            return header[value + 12:value + 16].hex().upper()
    return None


def folders_in(folder):
    return sorted(f for f in folder.iterdir() if f.is_dir() and not f.name.startswith("."))


def find_games(root, skip):
    """Each game as its name, its system and its files: what each is called on the console and where it is here, with the one
    that makes it show last. skip is told the name and the reason of what can't be shared."""
    taken = set()

    def games_folder(name):
        name = name if is_name(name) and name.lower() not in taken else name_for_console(name + ".", taken)
        taken.add(name.lower())
        return f"Games/{name}/"

    games = root / "Games"
    for folder in folders_in(games):
        main = next((f for f in folder.iterdir() if f.name.lower() == "default.xex"), None)
        if main:
            to = games_folder(folder.name)
            files = [(to + f.relative_to(folder).as_posix(), Part(f)) for f in files_under(folder) if f != main]
            yield folder.name, "Xbox 360", files + [(to + "default.xex", Part(main))]
    images = [f for f in files_under(games) if f.suffix.lower() == ".iso"]
    for image in images:
        # One in a folder of its own is often called just "game.iso".
        alone = image.parent != games and sum(one.parent == image.parent for one in images) == 1
        name = image.parent.name if alone else image.stem
        if (games / name / "default.xex").is_file():
            continue  # it was extracted
        try:
            inside = disc_files(image)
        except OSError as error:
            skip(image.name, error.strerror)
            continue
        main = next((file for file in inside or () if file[0].lower() == "default.xex"), None)
        if not main:
            skip(image.name, "it isn't a whole image of an Xbox 360 game")
            continue
        to = games_folder(name)
        # In the disc's order, which is the quickest to read.
        files = [(to + file, Part(image, start, size)) for file, start, size in sorted(inside, key=lambda one: one[1]) if file != main[0]]
        yield name, "Xbox 360", files + [(to + "default.xex", Part(image, main[1], main[2]))]
    content = root / "Content" / "0000000000000000"
    for package in sorted(content.glob("*/*/*")):
        if package.is_file() and package.parent.name in PACKAGE_KINDS:
            name = package_name(package)
            if name:
                files = files_under(package.with_name(package.name + ".data")) + [package]
                yield name, "Xbox 360", [(f.relative_to(root).as_posix(), Part(f)) for f in files]
    yield from find_roms(root / "Roms")


def find_roms(folder):
    taken = {}  # each folder's names on the console, and what each is here
    called = {}

    def call(file, to):
        """What a file is called on the console, in this folder."""
        names = taken.setdefault(to.lower(), {})
        if (file, to) not in called:
            name = file.name if is_name(file.name) and file.name.lower() not in names else name_for_console(file.name, names)
            names[name.lower()] = file
            called[file, to] = name
        return called[file, to]

    roms = [f for f in files_under(folder) if f.suffix.lower()[1:] in ROMS]
    parts = {f: named_files(f) for f in roms if f.suffix.lower() in (".cue", ".m3u")}
    inside = {part for names in parts.values() for part in names}
    # What has a good name keeps it.
    for rom in sorted((rom for rom in roms if rom not in inside), key=lambda one: (not is_name(one.name), one)):
        folders = rom.relative_to(folder).parts[:-1]
        system = ROMS[rom.suffix.lower()[1:]]
        if folders and folders[0].lower() in SYSTEM_FOLDERS:
            system = folders[0]
        else:
            folders = (system, *folders)
        to = "/".join(["Roms", *(one if is_name(one) else name_for_console(one + ".") for one in folders)]) + "/"
        files = list(dict.fromkeys(parts.get(rom, []))) + [rom]
        names = {file.name: call(file, to) for file in files}
        yield rom.stem, system, [(to + names[f.name], renamed(f, names) if f.suffix.lower() in (".cue", ".m3u") else Part(f)) for f in files]


def blocks_of(part):
    """The sha256 of each block. What the console checks as it comes."""
    left, blocks = part.length(), []
    with part.open() as file:
        file.seek(part.start)
        while left > 0 and (block := file.read(min(BLOCK, left))):
            blocks.append(hashlib.sha256(block).hexdigest())
            left -= len(block)
    return blocks


def write(path, text):
    """Whole or not at all, as it may be read meanwhile."""
    part = path.with_name(path.name + ".part")
    part.write_text(text, "utf-8")
    part.replace(path)


class Shelf:
    def __init__(self, root, name, only_whole=False, streaming=False):
        self.root, self.name = root, name
        self.only_whole = only_whole  # for another web server, which only has what's in the folder
        self.streaming = streaming  # whether the console offers to play from here
        self.shared = {}  # what may be asked for, by its address
        self.skipped = {}
        self.scanned = float("-inf")
        self.busy = threading.Lock()

    def scan(self):
        """Lists the games, reading only those that are new or changed."""
        lists = self.root / LISTS
        lists.mkdir(exist_ok=True)
        covers = {f"Covers/{f.name}": Part(f) for f in (self.root / "Covers").glob("*") if f.suffix in IMAGES and f.is_file()}
        games, shared, keep = [], {"games.json": Part(self.root / "games.json")} | covers, set()
        skipped = {}
        with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
            for name, system, files in find_games(self.root, skipped.__setitem__):
                try:
                    wrong = self.wrong_with(files, len(games))
                    if wrong:
                        skipped[name] = wrong
                        continue
                    shown = self.list_game(name, system, files, lists, pool)
                except OSError as error:  # taken away, or still being copied
                    skipped[name] = error.strerror or str(error)
                    continue
                games.append(shown)
                listed = shown["files"]
                keep.add(listed.rpartition("/")[2])
                shared[listed] = Part(self.root / listed)
                shared.update(files)
                self.publish(games, shared)
        for old in lists.glob("*.json"):
            if old.name not in keep:
                old.unlink()
        self.publish(games, shared)
        for name, why in skipped.items():
            if self.skipped.get(name) != why:
                print(f"  skipped {name}: {why}", flush=True)
        self.skipped = skipped
        self.scanned = time.monotonic()
        return len(games)

    def wrong_with(self, files, count):
        for path, part in files:
            if not all(map(is_name, path.split("/"))) or part.length() > FILE_MAX:
                return f"the console can't keep {path}"
            if self.only_whole and part != Part(self.root / path):
                return "another web server can't share it, as it's an image or isn't where the console wants it"
        return "it's too many for the console" if len(files) > FILES_MAX or count == GAMES_MAX else None

    def list_game(self, name, system, files, lists, pool):
        main = files[-1][0]
        game = hashlib.sha256(main.encode()).hexdigest()[:16]
        listed = lists / f"{game}.json"
        sizes = [part.length() for _, part in files]
        # As it always was for whole files, so that they aren't read again.
        stamp = hashlib.sha256(json.dumps([[path, size, part.path.stat().st_mtime_ns] + ([part.start] if part.size is not None else [])
                                           for (path, part), size in zip(files, sizes)]).encode()).hexdigest()
        try:
            known = json.loads(listed.read_text("utf-8"))
        except (OSError, ValueError):
            known = {}
        if known.get("stamp") != stamp:
            print(f"  reading {name}", flush=True)
            described = [{"path": path, "size": size, "blocks": blocks}
                         for (path, _), size, blocks in zip(files, sizes, pool.map(blocks_of, [part for _, part in files]))]
            write(listed, json.dumps({"block": BLOCK, "stamp": stamp, "files": described}))
            print(f"  ready: {name}", flush=True)
        shown = {"id": game, "name": name[:60], "system": system, "size": sum(sizes), "files": f"{LISTS}/{listed.name}", "path": main}
        if system == "Xbox 360" and (title := title_id(*files[-1])):
            shown["title"] = title
        return shown

    def publish(self, games, shared):
        write(self.root / "games.json", json.dumps({"format": FORMAT, "name": self.name, "streaming": self.streaming, "games": games}, ensure_ascii=False, indent="\t"))
        self.shared = dict(shared)

    def refresh(self):
        """Looks for new games. Who asked only waits a little: a big one that's new takes longer, and shows the next time."""
        if time.monotonic() - self.scanned < RESCAN_SECONDS or not self.busy.acquire(blocking=False):
            return

        def run():
            try:
                self.scan()
            finally:
                self.busy.release()

        scan = threading.Thread(target=run, daemon=True)
        scan.start()
        scan.join(WAIT_SECONDS)


def handler(shelf, password):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 60
        # A game that's played from here asks for small pieces, one after the other, and waits for each.
        disable_nagle_algorithm = True
        wbufsize = 64 * 1024

        def allowed(self):
            if not password:
                return True
            kind, _, given = self.headers.get("Authorization", "").partition(" ")
            try:
                typed = base64.b64decode(given).partition(b":")[2]
            except ValueError:
                typed = b""
            return kind == "Basic" and hmac.compare_digest(typed, password.encode())

        def refuse(self, status, **headers):
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self.allowed():
                return self.refuse(401, WWW_Authenticate='Basic realm="games"')
            path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path).lstrip("/")
            if path == "games.json":
                shelf.refresh()
            # Nothing but what's listed, wherever the address points.
            source = shelf.shared.get(path)
            try:
                size = source.length() if source else 0
                file = source.open() if source else None
            except OSError:
                file = None
            if not file:
                return self.refuse(404)
            with file:
                asked = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
                start = int(asked[1]) if asked else 0
                end = min(int(asked[2]), size - 1) if asked and asked[2] else size - 1
                if asked and start > end:
                    return self.refuse(416, Content_Range=f"bytes */{size}")
                self.send_response(206 if asked else 200)
                if asked:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Type", "application/json" if path.endswith(".json") else "application/octet-stream")
                self.send_header("Content-Length", str(end - start + 1))
                self.end_headers()
                if self.command == "HEAD" or end < start:
                    return
                file.seek(source.start + start)
                left = end - start + 1
                try:
                    while left and (data := file.read(min(left, 1024 * 1024))):
                        self.wfile.write(data)
                        left -= len(data)
                except OSError:
                    pass  # it went away, and will ask for the rest
                self.close_connection |= left > 0

        def log_message(self, *_):
            pass

    return Handler


def own_address():
    """This computer's at home. Nothing is sent to find it."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def remembered():
    """Where the folder that was chosen is written down."""
    home = os.environ.get("APPDATA") if os.name == "nt" else os.environ.get("XDG_CONFIG_HOME")
    return Path(home or Path.home() / ".config") / "xtreme360" / "server.json"


def recall():
    """What was chosen before."""
    try:
        known = json.loads(remembered().read_text("utf-8"))
    except (OSError, ValueError):
        known = None
    return known if isinstance(known, dict) else {}


def remember(**chosen):
    note = remembered()
    known = recall()
    if known | chosen != known:
        note.parent.mkdir(parents=True, exist_ok=True)
        write(note, json.dumps(known | chosen, ensure_ascii=False))


def choose_streaming(given):
    """Off until it's turned on."""
    if not given:
        return recall().get("streaming") is True
    try:
        remember(streaming=given == "on")
    except OSError:
        pass  # it's for this time only
    return given == "on"


def choose_folder(given):
    """The one that was given, the one from the last time, or the one that's typed now."""
    if not given:
        if isinstance(known := recall().get("folder"), str):
            return Path(known)
        usual = Path.home() / "Xtreme360"
        if not sys.stdin.isatty():
            sys.exit("say which folder: xtreme360_server.py <folder>")
        given = input(f"Folder for your games / Pasta dos seus jogos [{usual}]: ").strip().strip("\"'") or usual
    folder = Path(given).expanduser().resolve()
    try:
        folder.mkdir(exist_ok=True)
        remember(folder=str(folder))
    except OSError as error:
        if not folder.is_dir():
            sys.exit(f"{folder} can't be used: {error.strerror}")
    return folder


def main():
    parser = argparse.ArgumentParser(description="Shares copies of your own games with your Xbox 360, for Xtreme360 to install or play.")
    parser.add_argument("folder", nargs="?", help="where your games are; made if it isn't there, and remembered for the next time")
    parser.add_argument("--name", default="", help="what Xtreme360 shows (the folder's name)")
    parser.add_argument("--port", type=int, default=8360)
    parser.add_argument("--password", default=os.environ.get("XTREME360_PASSWORD", ""), help="asked of whoever connects")
    parser.add_argument("--streaming", choices=("on", "off"), help="lets Xbox 360 games be played over the network, without downloading them; off at first, and remembered")
    parser.add_argument("--index-only", action="store_true", help="write the lists for another web server to share")
    options = parser.parse_args()
    root = choose_folder(options.folder)
    try:
        for name in ("Games", "Content/0000000000000000", "Roms", "Covers"):
            (root / name).mkdir(parents=True, exist_ok=True)
    except OSError as error:
        sys.exit(f"{root} can't be used: {error.strerror}")
    shelf = Shelf(root, options.name or root.name, options.index_only, choose_streaming(options.streaming))
    if options.index_only:
        print(f"{shelf.scan()} games in {root / 'games.json'}")
        return
    try:
        server = http.server.ThreadingHTTPServer(("", options.port), handler(shelf, options.password))
    except OSError as error:
        sys.exit(f"port {options.port} can't be used, perhaps the server is already running: {error.strerror}")
    server.daemon_threads = True
    print(f"Folder / Pasta: {root}", flush=True)
    print("Streaming: on" if shelf.streaming else "Streaming: off (--streaming on)", flush=True)
    print(f"In Xtreme360, Settings, General, Game servers, type {own_address()}:{options.port}", flush=True)
    if options.password:
        print("with any name and the password before it, as in me:password@" + f"{own_address()}:{options.port}", flush=True)
    print(f"For covers, in Settings, General: {own_address()}:{options.port}/Covers", flush=True)
    shelf.refresh()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
