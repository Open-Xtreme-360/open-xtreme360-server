#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Shares a folder with copies of your own games with your Xbox 360, where Xtreme360 installs them.

The folder is laid out as the console's hard drive is:

    Games/<name>/default.xex                         a game in a folder
    Content/0000000000000000/<title>/<type>/<file>   a Games on Demand or Arcade package
    Roms/<system>/...                                another console's games
    Covers/<title>.jpg                               your own images, by title ID or a ROM's name

It writes games.json and .xtreme360/ there, so any other web server can share the same folder too.
"""
import argparse
import base64
import hashlib
import hmac
import http.server
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

FORMAT = "xtreme360-games-1"
BLOCK = 4 * 1024 * 1024
FILE_MAX = 0xFFFFFFFF  # the console's file system's
NAME_MAX = 42
GAMES_MAX, FILES_MAX = 10000, 20000  # what the console reads
LISTS = ".xtreme360"
IMAGES = {".jpg", ".png"}
PACKAGE_KINDS = {"00004000", "00005000", "00007000", "000D0000"}
ROMS = {"nes", "unf", "unif", "gb", "gbc", "dmg", "gba", "sfc", "smc", "md", "gen", "cue", "m3u", "chd", "pbp"}
RESCAN_SECONDS = 30


def is_name(name):
    """Whether the console takes it as a file's name."""
    return (0 < len(name) <= NAME_MAX and name[0] != " " and name[-1] not in " ."
            and all(" " <= c < "\x7f" and c not in '<>:"/\\|?*+,;=' for c in name))


def files_under(folder):
    return sorted(Path(where, name) for where, _, names in os.walk(folder) for name in names if not name.startswith("."))


def named_files(path):
    """A CD's .cue names its tracks, and an .m3u its discs."""
    text = path.read_text("utf-8", "replace")
    if path.suffix.lower() == ".m3u":
        names = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]
    else:
        names = [a or b for a, b in re.findall(r'^\s*FILE\s+(?:"([^"]+)"|(\S+))', text, re.M | re.I)]
    found = []
    for name in names:
        part = path.parent / name
        if part.parent == path.parent and part.is_file():
            found += named_files(part) if part.suffix.lower() == ".cue" else []
            found.append(part)
    return found


def package_name(path):
    """As its maker wrote it in the package's header, which is where the console reads it from."""
    with open(path, "rb") as file:
        header = file.read(0x511)
    if header[:4] not in (b"CON ", b"LIVE", b"PIRS"):
        return None
    return header[0x411:0x511].decode("utf-16-be", "replace").split("\0")[0].strip() or path.name


def title_id(main):
    """An Xbox 360 game's, for its cover: from a package's folder, or from its program's header."""
    if main.parent.name in PACKAGE_KINDS:
        return main.parent.parent.name.upper()
    with open(main, "rb") as file:
        header = file.read(0x10000)
    if header[:4] != b"XEX2" or len(header) < 0x18:
        return None
    for at in range(0x18, min(0x18 + 8 * int.from_bytes(header[0x14:0x18], "big"), len(header) - 7), 8):
        key, value = (int.from_bytes(header[i:i + 4], "big") for i in (at, at + 4))
        if key == 0x00040006 and value + 16 <= len(header):
            return header[value + 12:value + 16].hex().upper()
    return None


def find_games(root):
    """Each game as its name, its system and its files, with the one that makes it show last."""
    for folder in sorted((root / "Games").glob("*/")):
        main = folder / "default.xex"
        if main.is_file():
            yield folder.name, "Xbox 360", [f for f in files_under(folder) if f != main] + [main]
    for package in sorted((root / "Content" / "0000000000000000").glob("*/*/*")):
        if package.is_file() and package.parent.name in PACKAGE_KINDS:
            name = package_name(package)
            if name:
                yield name, "Xbox 360", files_under(package.with_name(package.name + ".data")) + [package]
    for system in sorted((root / "Roms").glob("*/")):
        roms = [f for f in files_under(system) if f.suffix.lower()[1:] in ROMS]
        parts = {f: named_files(f) for f in roms if f.suffix.lower() in (".cue", ".m3u")}
        inside = {part for names in parts.values() for part in names}
        for rom in roms:
            if rom not in inside:
                yield rom.stem, system.name, list(dict.fromkeys(parts.get(rom, []))) + [rom]


def blocks_of(path):
    """The sha256 of each block. What the console checks as it comes."""
    with open(path, "rb") as file:
        return [hashlib.sha256(block).hexdigest() for block in iter(lambda: file.read(BLOCK), b"")]


def write(path, text):
    """Whole or not at all, as it may be read meanwhile."""
    part = path.with_name(path.name + ".part")
    part.write_text(text, "utf-8")
    part.replace(path)


class Shelf:
    def __init__(self, root, name):
        self.root, self.name = root, name
        self.shared = {}  # what may be asked for, by its address
        self.scanned = float("-inf")
        self.busy = threading.Lock()

    def scan(self):
        """Lists the games, reading only those that are new or changed."""
        lists = self.root / LISTS
        lists.mkdir(exist_ok=True)
        covers = {f"Covers/{f.name}": f for f in (self.root / "Covers").glob("*") if f.suffix in IMAGES and f.is_file()}
        games, shared, keep = [], {"games.json": self.root / "games.json"} | covers, set()
        with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
            for name, system, files in find_games(self.root):
                paths = [f.relative_to(self.root).as_posix() for f in files]
                wrong = next((p for p, f in zip(paths, files) if not all(map(is_name, p.split("/"))) or f.stat().st_size > FILE_MAX), None)
                if wrong or len(files) > FILES_MAX or len(games) == GAMES_MAX:
                    print(f"  skipped {name}: " + (f"the console can't keep {wrong}" if wrong else "it's too many for the console"), flush=True)
                    continue
                game = hashlib.sha256(paths[-1].encode()).hexdigest()[:16]
                listed = lists / f"{game}.json"
                sizes = [f.stat().st_size for f in files]
                stamp = hashlib.sha256(json.dumps([[p, s, f.stat().st_mtime_ns] for p, s, f in zip(paths, sizes, files)]).encode()).hexdigest()
                try:
                    known = json.loads(listed.read_text("utf-8"))
                except (OSError, ValueError):
                    known = {}
                if known.get("stamp") != stamp:
                    print(f"  reading {name}", flush=True)
                    described = [{"path": p, "size": size, "blocks": blocks}
                                 for p, size, blocks in zip(paths, sizes, pool.map(blocks_of, files))]
                    write(listed, json.dumps({"block": BLOCK, "stamp": stamp, "files": described}))
                keep.add(listed.name)
                shown = {"id": game, "name": name[:60], "system": system, "size": sum(sizes), "files": f"{LISTS}/{listed.name}", "path": paths[-1]}
                if system == "Xbox 360" and (title := title_id(files[-1])):
                    shown["title"] = title
                games.append(shown)
                shared[f"{LISTS}/{listed.name}"] = listed
                shared.update(zip(paths, files))
                self.publish(games, shared)
        for old in lists.glob("*.json"):
            if old.name not in keep:
                old.unlink()
        self.publish(games, shared)
        self.scanned = time.monotonic()
        return len(games)

    def publish(self, games, shared):
        write(self.root / "games.json", json.dumps({"format": FORMAT, "name": self.name, "games": games}, ensure_ascii=False, indent="\t"))
        self.shared = dict(shared)

    def refresh(self):
        """Looks for new games, without making who asked wait."""
        if time.monotonic() - self.scanned < RESCAN_SECONDS or not self.busy.acquire(blocking=False):
            return

        def run():
            try:
                self.scan()
            finally:
                self.busy.release()

        threading.Thread(target=run, daemon=True).start()


def handler(shelf, password):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 60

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
                file = open(source, "rb") if source else None
            except OSError:
                file = None
            if not file:
                return self.refuse(404)
            with file:
                size = os.fstat(file.fileno()).st_size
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
                file.seek(start)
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


def main():
    parser = argparse.ArgumentParser(description="Shares copies of your own games with your Xbox 360, for Xtreme360 to install.")
    parser.add_argument("folder", type=Path, help="with Games, Content, Roms and Covers in it")
    parser.add_argument("--name", default="", help="what Xtreme360 shows (the folder's name)")
    parser.add_argument("--port", type=int, default=8360)
    parser.add_argument("--password", default=os.environ.get("XTREME360_PASSWORD", ""), help="asked of whoever connects")
    parser.add_argument("--index-only", action="store_true", help="write the lists for another web server to share")
    options = parser.parse_args()
    root = options.folder.resolve()
    if not root.is_dir():
        sys.exit(f"{root} isn't a folder")
    for name in ("Games", "Content/0000000000000000", "Roms", "Covers"):
        (root / name).mkdir(parents=True, exist_ok=True)
    shelf = Shelf(root, options.name or root.name)
    if options.index_only:
        print(f"{shelf.scan()} games in {root / 'games.json'}")
        return
    server = http.server.ThreadingHTTPServer(("", options.port), handler(shelf, options.password))
    server.daemon_threads = True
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
