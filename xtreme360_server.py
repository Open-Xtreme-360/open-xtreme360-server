#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Shares a folder with copies of your own games with your Xbox 360, where Xtreme360 installs them.

The folder is laid out as the console's hard drive is:

    Games/<name>.iso                                 a disc's image, shared as the folder that's inside it
    Games/<name>/default.xex                         a game in a folder
    Games/<name>.zar, .cso                           the same, compressed, and read as they are
    Games/<name>.zip, .7z, .rar                      any of these, unpacked beside it, in Unpacked/; also one in parts
    Content/0000000000000000/<title>/<type>/<file>   a Games on Demand or Arcade package
    Roms/                                            other consoles' games, in a folder for each system or not
    Covers/<title>.jpg                               your own images, by title ID or a ROM's name

It writes games.json, .xtreme360/ and what it unpacks there, and changes nothing else. With --prepare it makes them all ready
at once, and deletes each archive it has unpacked. With --index-only any other web server can share the
same folder, but for what isn't there as the console wants it: images, and ROMs out of place.
"""
import argparse
import base64
import contextlib
import ctypes
import hashlib
import hmac
import http.server
import io
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
import zipfile
import zlib
from array import array
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

try:
    import fcntl
except ImportError:
    fcntl = None  # not on this system

FORMAT = "xtreme360-games-1"
BLOCK = 4 * 1024 * 1024
FILE_MAX = 0xFFFFFFFF  # the console's file system's
NAME_MAX = 42
GAMES_MAX, FILES_MAX = 10000, 20000  # what the console reads
LISTS = ".xtreme360"
IMAGES = {".jpg", ".png"}
PACKAGE_KINDS = {"00004000", "00005000", "00007000", "000D0000"}
ADD_ON = "00000002"  # and what some discs install for another to play
UNPACKED = "Unpacked"
DISC_FOLDER = re.compile(r"(dvd|cd|dis[ck])[ ._-]*\d+", re.I)
# An archive's name, whole or in parts: .zip, .7z.001, .part01.rar, or .rar with .r00 and on.
ARCHIVE = re.compile(r"(.+?)(?:\.part(\d+))?\.(?:(zip|7z|rar)(?:\.(\d{3}))?|[r-z]\d\d)", re.I)
COPYING_SECONDS = 10  # since it last changed, before it's taken as whole
SPARE_BYTES = 1024 ** 3  # left free on this computer
# Each system's folder, and its games' extensions.
SYSTEMS = {"NES": "nes unf unif", "GB": "gb dmg", "GBC": "gbc", "GBA": "gba", "SNES": "sfc smc", "Mega Drive": "md gen",
           "PS1": "cue m3u chd pbp"}
ROMS = {extension: system for system, extensions in SYSTEMS.items() for extension in extensions.split()}
# What people call those folders. What's in any other goes to its system's.
SYSTEM_FOLDERS = {name.lower() for name in SYSTEMS} | {
    "famicom", "nintendo", "super nintendo", "super nes", "super famicom", "game boy", "gameboy", "game boy color", "game boy advance",
    "megadrive", "genesis", "sega genesis", "sega mega drive", "psx", "playstation", "playstation 1"}
SECTOR = 2048
DISC_STARTS = (0, 0xFD90000, 0x2080000, 0x18300000, 0xFB20, 0x20600)  # where the game's part of a disc's image may begin
DISC_MAGIC = b"MICROSOFT*XBOX*MEDIA"
# A disc's image. The second of one in pieces, such as game.iso.001, or game.1.iso with game.2.iso.
IMAGE = re.compile(r"(.+?)(?:\.xiso)?\.(?:iso|xiso|img|cso|zar)(?:\.0*[01])?", re.I)
NEXT_PIECE = re.compile(r".+\.(?:iso|xiso|img)\.(?!0*[01]$)\d{1,3}", re.I)
RESCAN_SECONDS = 5
WAIT_SECONDS = 1.5  # for that, before the list is answered as it was
WANTED_SECONDS = 5  # for a game that isn't ready and was asked for, before the console is told to ask again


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
        return io.BytesIO(self.text) if self.text is not None else open_image(self.path) if self.size is not None else open(self.path, "rb")

    def read(self, count):
        with self.open() as file:
            file.seek(self.start)
            return file.read(min(count, self.length()))


class Damaged(OSError):
    """A file that isn't as its kind is."""

    def __init__(self, why):
        super().__init__(None, why)


class Blocks(io.RawIOBase):
    """What's in a file that is kept in pieces, read as if it were whole. The last piece stays, as what's next is often in it."""

    def __init__(self, total, block):
        self.total, self.block, self.at, self.last = total, block, 0, (-1, b"")

    file = None

    def close(self):
        if self.file:
            self.file.close()
        super().close()

    def readable(self):
        return True

    def seek(self, at, whence=0):
        self.at = at
        return at

    def read(self, count=-1):
        left = max(0, self.total - self.at if count < 0 else min(count, self.total - self.at))
        found = []
        while left:
            number, start = divmod(self.at, self.block)
            if self.last[0] != number:
                self.last = number, self.piece(number)
            taken = self.last[1][start:start + left]
            if not taken:
                raise Damaged("a part of it is missing")
            found.append(taken)
            self.at += len(taken)
            left -= len(taken)
        return b"".join(found)


class Cso(Blocks):
    """An image with each block compressed, or not if it wouldn't help."""

    def __init__(self, path):
        self.index, self.shift, total, block = cso_index(path, path.stat().st_mtime_ns)
        super().__init__(total, block)
        self.file = open(path, "rb")

    def piece(self, number):
        start, end = self.index[number], self.index[number + 1]
        self.file.seek((start & 0x7FFFFFFF) << self.shift)
        data = self.file.read(((end & 0x7FFFFFFF) - (start & 0x7FFFFFFF)) << self.shift)
        try:
            return data[:self.block] if start >> 31 else zlib.decompressobj(-15).decompress(data, self.block)
        except zlib.error:
            raise Damaged("it's damaged") from None


@lru_cache(4)
def cso_index(path, _):
    with open(path, "rb") as file:
        magic, _, total, block, version, shift = struct.unpack("<4sIQIBB", file.read(22).ljust(22, b"\0"))
        if magic != b"CISO" or version > 1 or not 512 <= block <= 1024 * 1024 or not 0 < total < 1 << 40:
            raise Damaged("it isn't a .cso this can read")
        file.seek(24)
        index = array("I", file.read(4 * (-(-total // block) + 1)))
    if sys.byteorder == "big":
        index.byteswap()
    if len(index) != -(-total // block) + 1:
        raise Damaged("a part of it is missing")
    return index, shift, total, block


class Zar(Blocks):
    """What's in a .zar, one file after the other."""
    PIECE, GROUP = 64 * 1024, 16

    def __init__(self, path):
        self.groups, _, total = zar_index(path, path.stat().st_mtime_ns)
        super().__init__(total, self.PIECE)
        self.file = open(path, "rb")

    def piece(self, number):
        group, inside = divmod(number, self.GROUP)
        start, *sizes = struct.unpack_from(">Q16H", self.groups, group * 40)
        self.file.seek(start + sum(sizes[:inside]) + inside)
        size = sizes[inside] + 1
        data = self.file.read(size)
        return data if size == self.PIECE else unzstd(data, self.PIECE)


@lru_cache(4)
def zar_index(path, _):
    """Where its blocks are, its files as disc_files says them, and how much they all take."""
    total = path.stat().st_size
    with open(path, "rb") as file:
        file.seek(max(0, total - 144))
        foot = file.read(144).ljust(144, b"\0")
        places = [struct.unpack_from(">QQ", foot, 16 * i) for i in range(4)]
        if struct.unpack_from(">QII", foot, 128) != (total, 0x61BF3A01, 0x169F52D6) or any(start + size > total for start, size in places):
            raise Damaged("it isn't a whole .zar")
        if places[0][0] or max(size for _, size in places[1:]) > 256 * 1024 * 1024:
            raise Damaged("it isn't a .zar this can read")

        def section(number):
            file.seek(places[number][0])
            return file.read(places[number][1])

        groups, names, tree = map(section, (1, 2, 3))

    def name_at(at):
        size = names[at] & 0x7F
        if names[at] & 0x80:
            at += 1
            size |= names[at] << 7
        return names[at + 1:at + 1 + size].decode("utf-8", "replace")

    found, folders, seen = [], [("", 0)], set()
    try:
        while folders:
            folder, node = folders.pop()
            _, first, count, _ = struct.unpack_from(">4I", tree, 16 * node)
            for child in range(first, first + count):
                if child in seen:
                    raise Damaged("it's damaged")
                seen.add(child)
                kind, low, size, high = struct.unpack_from(">4I", tree, 16 * child)
                name = name_at(kind & 0x7FFFFFFF)
                if not folder and name.lower() == "$systemupdate":
                    continue
                if kind >> 31:
                    found.append((folder + name, (high & 0xFFFF) << 32 | low, high >> 16 << 32 | size))
                else:
                    folders.append((folder + name + "/", child))
    except (struct.error, IndexError):
        raise Damaged("it's damaged") from None
    return groups, found, len(groups) // 40 * Zar.GROUP * Zar.PIECE


@lru_cache(1)
def zstd():
    for name in ("libzstd.so.1", "libzstd.1.dylib", "libzstd.dll"):
        with contextlib.suppress(OSError):
            library = ctypes.CDLL(name)
            library.ZSTD_decompress.restype = ctypes.c_size_t
            library.ZSTD_decompress.argtypes = ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t
            return library
    raise Damaged("it takes libzstd to open it, which isn't here")


def unzstd(data, size):
    out = ctypes.create_string_buffer(size)
    if zstd().ZSTD_decompress(out, size, data, len(data)) != size:
        raise Damaged("it's damaged")
    return out.raw


class Pieces(Blocks):
    """An image cut in files, all as big as the first but the last."""

    def __init__(self, paths):
        self.paths = paths
        sizes = [path.stat().st_size for path in paths]
        super().__init__(sum(sizes), 1024 * 1024)
        self.starts = [sum(sizes[:i]) for i in range(len(sizes))]

    def piece(self, number):
        found = b""
        for path, start in zip(self.paths, self.starts):
            at = number * self.block + len(found) - start
            if at >= 0 and len(found) < self.block:
                with open(path, "rb") as file:
                    file.seek(at)
                    found += file.read(self.block - len(found))
        return found


def pieces_of(image):
    """The files an image is in, from its first."""
    if named := re.fullmatch(r"(.+\.)(0*)([01])", image.name):
        names = (f"{named[1]}{number:0{len(named[2]) + 1}}" for number in range(int(named[3]) + 1, 1000))
    elif named := re.fullmatch(r"(.+\.)1(\.x?iso)", image.name, re.I):
        names = (f"{named[1]}{number}{named[2]}" for number in range(2, 100))
    else:
        return [image]
    found = [image]
    for name in names:
        if not (piece := image.with_name(name)).is_file():
            break
        # Another disc, and not more of this one.
        if named.re.groups == 2 and disc_start(piece) is not None:
            break
        found.append(piece)
    return found


def name_of(image):
    """Its name without what only says what kind it is, or which piece."""
    stem = IMAGE.fullmatch(image.name)[1]
    return stem.removesuffix(".1") if len(pieces_of(image)) > 1 else stem


def open_image(image):
    kind = image.suffix.lower()
    if kind in (".cso", ".zar"):
        return Cso(image) if kind == ".cso" else Zar(image)
    pieces = pieces_of(image)
    return Pieces(pieces) if len(pieces) > 1 else open(image, "rb")


def disc_start(image):
    """Where the game's part begins in one that isn't compressed."""
    with open(image, "rb") as file:
        for base in DISC_STARTS:
            file.seek(base + 32 * SECTOR)
            if file.read(20) == DISC_MAGIC:
                return base
    return None


def disc_files(image):
    """The files in an Xbox 360 disc's image, each with where it starts and its size. None if it isn't one, or not whole yet."""
    if image.suffix.lower() == ".zar":
        zstd()
        return zar_index(image, image.stat().st_mtime_ns)[1]
    with open_image(image) as file:
        total = file.total if isinstance(file, Blocks) else image.stat().st_size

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
            if len(table) < size:
                return None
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


def read_package(path):
    """Its name as its maker wrote it, its kind and its title, from its header, which is where the console reads them from."""
    with open(path, "rb") as file:
        header = file.read(0x511)
    if header[:4] not in (b"CON ", b"LIVE", b"PIRS"):
        return None
    name = header[0x411:0x511].decode("utf-16-be", "replace").split("\0")[0].strip() or path.name
    return name, header[0x344:0x348].hex().upper(), header[0x360:0x364].hex().upper()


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


class Disc(NamedTuple):
    """A copy of one: an image, or a folder with what was in it."""
    folder: Path  # that one, or the one the image is in
    image: Path | None
    files: list  # each file's path in the disc, and where it is here
    main: tuple  # its program, which isn't among those
    title: str | None

    def add_ons(self):
        """What it has for the hard drive, by where that goes."""
        found = {}
        for path, part in self.files:
            parts = path.split("/")
            if len(parts) == 5 and parts[0].lower() == "content" and parts[1] == "0" * 16 and parts[3] == ADD_ON:
                found["/".join(["Content", parts[1], parts[2].upper(), *parts[3:]])] = part
        return found

    def installs(self):
        """Whether it's only there to install what another disc plays: most of it is for the hard drive."""
        add_ons = self.add_ons()
        return bool(add_ons) and 2 * sum(part.length() for part in add_ons.values()) > sum(part.length() for _, part in self.files)


class Found(NamedTuple):
    """What's in Games, before any of it is read."""
    folders: list  # with a default.xex, each with that
    images: list
    packages: list  # what may be one
    archives: dict  # each one's first part, with all of them


def look_in(games):
    def with_program(folder, levels=6):
        for inner in folders_in(folder):
            main = next((f for f in inner.iterdir() if f.name.lower() == "default.xex"), None)
            if main:
                yield inner, main
            elif levels:
                yield from with_program(inner, levels - 1)

    folders = list(with_program(games))
    inside = {folder for folder, _ in folders}
    every = files_under(games)
    # A game's own files are its own, whatever they're called.
    loose = [f for f in every if inside.isdisjoint(f.parents)]
    parts = {}
    for file in loose:
        if named := ARCHIVE.fullmatch(file.name):
            stem, part, kind, number = named.groups()
            first = bool(kind) and int(part or 1) == 1 and int(number or 1) == 1
            parts.setdefault((file.parent, stem.lower()), []).append((not first, file))
    archives = {min(files)[1]: [file for _, file in files] for files in parts.values() if not min(files)[0]}
    packages = [f for f in loose if not f.suffix and not any(parent.suffix == ".data" for parent in f.parents)]
    images = [f for f in loose if IMAGE.fullmatch(f.name) and not NEXT_PIECE.fullmatch(f.name)]
    later = {piece for image in images for piece in pieces_of(image)[1:]}
    images = [f for f in images if f not in later]
    return Found(folders, images + [f for f in every if f.suffix.lower() == ".iso" and f not in loose], packages, archives)


def place_of(folder, games):
    """The folder that says which game is in this one, and a name for when that has other games too."""
    disc, own = "", ""
    while folder != games:
        if DISC_FOLDER.fullmatch(folder.name):
            disc = f" {folder.name}{disc}"
            folder = folder.parent
        elif folder.parent.name == UNPACKED and folder.parent.parent != games:
            own = own or folder.name
            folder = folder.parent.parent
        else:
            break
    return folder, ((own or (folder.name if folder != games else "")) + disc).strip()


def find_discs(games, found, skip):
    for folder, main in found.folders:
        files = [(f.relative_to(folder).as_posix(), Part(f)) for f in files_under(folder) if f != main]
        yield Disc(folder, None, files, ("default.xex", Part(main)), title_id("", Part(main)))
    for image in found.images:
        try:
            inside = disc_files(image)
            # In the disc's order, which is the quickest to read.
            files = [(path, Part(image, start, size)) for path, start, size in sorted(inside or (), key=lambda one: one[1])]
            main = next((file for file in files if file[0].lower() == "default.xex"), None)
            if not main:
                skip(image.name, "it isn't a whole image of an Xbox 360 game")
                continue
            files.remove(main)
            yield Disc(image.parent, image, files, ("default.xex", main[1]), title_id("", main[1]))
        except OSError as error:
            skip(image.name, error.strerror)


def find_games(root, skip):
    """Each game as its name, its system and its files: what each is called on the console and where it is here, with the one
    that makes it show last. skip is told the name and the reason of what can't be shared."""
    taken = set()

    def games_folder(name):
        name = name if is_name(name) and name.lower() not in taken else name_for_console(name + ".", taken)
        taken.add(name.lower())
        return f"Games/{name}/"

    games = root / "Games"
    found = look_in(games)
    discs = list(find_discs(games, found, skip))
    installers, played = {}, set()
    for disc in discs:
        if disc.title and disc.installs():
            installers.setdefault(disc.title, []).append(disc)
        else:
            played.add(disc.title)
    # One that only installs is part of its game, if the disc that plays is here too.
    alone = [disc for disc in discs if disc.title in played and disc in installers.get(disc.title, ())]
    discs = [disc for disc in discs if disc not in alone]
    beside = Counter(image.parent for image in found.images)
    places = Counter(place_of(folder, games)[0] for folder in [folder for folder, _ in found.folders] + [image.parent for image in found.images])
    places.subtract(place_of(disc.folder, games)[0] for disc in alone)
    for disc in discs:
        place, own = place_of(disc.folder, games)
        # An image in a folder of its own is often called just "game.iso".
        if place != games and places[place] == 1:
            name = place.name
        else:
            name = own if not disc.image or (place != games and beside[disc.folder] == 1) else name_of(disc.image)
        if disc.image and (games / name / "default.xex").is_file():
            continue  # it was extracted
        add_ons = {to: part for other in installers.get(disc.title, ()) if other in alone for to, part in other.add_ons().items()}
        to = games_folder(name)
        yield name, "Xbox 360", [*add_ons.items(), *((to + path, part) for path, part in disc.files), (to + disc.main[0], disc.main[1])]
    here = set()
    for package in sorted((root / "Content" / "0000000000000000").glob("*/*/*")) + found.packages:
        if not package.is_file() or (package not in found.packages and package.parent.name not in PACKAGE_KINDS):
            continue
        read = read_package(package)
        if not read:
            continue
        name, kind, title = read
        folder = package.parent.relative_to(root).as_posix()
        if package in found.packages:
            if kind not in PACKAGE_KINDS:
                skip(package.name, f"{name} is an add-on or an update, not a game")
                continue
            folder = f"Content/0000000000000000/{title}/{kind}"
        if f"{folder}/{package.name}".lower() in here:
            continue
        here.add(f"{folder}/{package.name}".lower())
        files = files_under(package.with_name(package.name + ".data")) + [package]
        yield name, "Xbox 360", [(f"{folder}/{f.relative_to(package.parent).as_posix()}", Part(f)) for f in files]
    yield from find_roms(root / "Roms")


def seven_zip():
    usual = Path(os.environ.get("ProgramFiles", "")) / "7-Zip" / "7z.exe"
    return next(filter(None, map(shutil.which, ("7zz", "7z", "7za"))), str(usual) if os.name == "nt" and usual.is_file() else None)


def run(*command):
    """What it printed, or nothing if it failed. It's never let ask for a password."""
    done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


class CantUnpack(Exception):
    def __init__(self, why="it's damaged, has a password, or a part of it is missing"):
        super().__init__(why)


def unpack(archive, folder):
    """All that's in it, checked as it's unpacked."""
    def room_for(size):
        if size + SPARE_BYTES > shutil.disk_usage(folder).free:
            raise CantUnpack(f"it needs {size / 1e9:.1f} GB free to be unpacked")

    if archive.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(archive) as file:
                room_for(sum(one.file_size for one in file.infolist()))
                return file.extractall(folder)
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError):
            pass  # in parts, of a newer kind, or with a password
    if seven := seven_zip():
        listed = run(seven, "l", "-slt", "-pnone", "--", str(archive))
        if listed is not None:
            room_for(sum(map(int, re.findall(r"^Size = (\d+)", listed.partition("\n----------")[2], re.M))))
            if run(seven, "x", "-y", "-pnone", f"-o{folder}", "--", str(archive)) is None:
                raise CantUnpack
            return
    unar = shutil.which("unar")
    if unar and shutil.which("unar") and shutil.which("lsar"):
        listed = run("lsar", "-j", "-p", "none", str(archive))
        if listed is not None:
            room_for(sum(map(int, re.findall(r'"XADFileSize": (\d+)', listed))))
            if run("unar", "-q", "-D", "-f", "-p", "none", "-o", str(folder), str(archive)) is None:
                raise CantUnpack
            return
    if unar:
        raise CantUnpack
    raise CantUnpack(f"it takes {'unar' if seven else '7-Zip or unar'} to open it, which isn't here; or it's damaged, or has a password")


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


def blocks_of(part, told=lambda count: None):
    """The sha256 of each block. What the console checks as it comes."""
    left, blocks = part.length(), []
    with part.open() as file:
        file.seek(part.start)
        while left > 0 and (block := file.read(min(BLOCK, left))):
            blocks.append(hashlib.sha256(block).hexdigest())
            left -= len(block)
            told(len(block))
    return blocks


def write(path, text):
    """Whole or not at all, as it may be read meanwhile."""
    part = path.with_name(path.name + ".part")
    part.write_text(text, "utf-8")
    part.replace(path)


@contextlib.contextmanager
def alone_in(root):
    """Only one program at a time makes games ready in a folder: the server, or --prepare."""
    lists = root / LISTS
    lists.mkdir(exist_ok=True)
    with open(lists / "lock", "a") as lock:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


class Waiting(NamedTuple):
    """A game that's shown and isn't ready: the console asks for its list when it's chosen."""
    name: str
    stamp: str
    files: list


class Archive(NamedTuple):
    """One that wasn't unpacked yet."""
    path: Path
    parts: list
    into: Path
    state: tuple  # what it was like


class Shelf:
    def __init__(self, root, name, only_whole=False, streaming=False, clean=False):
        self.root, self.name = root, name
        self.only_whole = only_whole  # for another web server, which only has what's in the folder
        self.streaming = streaming  # whether the console offers to play from here
        self.clean = clean  # whether an archive is deleted once its game is ready
        self.shared = {}  # what may be asked for, by its address
        self.waiting = {}  # by the address of its list: a game that isn't ready, or an archive
        self.wanted = []  # of those, what the console asked for
        self.stamps = {}  # each list's, with when it was written
        self.skipped = {}
        self.broken = {}  # by what it was like, why a game couldn't be read
        self.failed = {}  # each archive that couldn't be unpacked, as it was then, and why
        self.scanned = float("-inf")
        self.busy = threading.Lock()

    def scan(self):
        """Shows all the games, and then makes them ready one at a time, with what was asked for first."""
        self.list_games()
        with alone_in(self.root):
            count = self.list_games(tidy=True)
            while self.waiting:
                address = next((one for one in self.wanted if one in self.waiting), None)
                address = address or min(self.waiting, key=lambda one: isinstance(self.waiting[one], Archive))
                one = self.waiting[address]
                if isinstance(one, Archive):
                    self.unpack_one(one)
                    count = self.list_games()
                elif self.read_game(address, one):
                    del self.waiting[address]
                    self.publish()
                else:
                    count = self.list_games()
            if self.clean:
                self.delete_unpacked()
        self.wanted.clear()
        return count

    def find_archives(self):
        """Those to unpack, and why the others can't be."""
        found = look_in(self.root / "Games")
        there = [folder for folder, _ in found.folders] + found.images + found.packages + list(found.archives)
        tools = seven_zip(), shutil.which("unar")
        waiting, skipped = [], {}
        for archive, parts in found.archives.items():
            stem = ARCHIVE.fullmatch(archive.name)[1]
            into = archive.parent / UNPACKED / stem
            # Here already, or unpacked by hand beside it.
            if any(into in one.parents or one == into or one in (archive.with_name(stem), archive.with_name(stem + ".iso")) for one in there):
                continue
            try:
                state = tools, self.look_of(parts)
            except OSError as error:
                skipped[archive.name] = error.strerror
                continue
            if UNPACKED not in archive.parts and 0 <= time.time() - max(changed for _, _, changed in state[1]) / 1e9 < COPYING_SECONDS:
                skipped[archive.name] = "it may still be being copied; it's looked at again the next time"
            elif self.failed.get(archive, (None,))[0] == state:
                skipped[archive.name] = self.failed[archive][1]
            else:
                waiting.append(Archive(archive, parts, into, state))
        return waiting, skipped

    @staticmethod
    def look_of(parts):
        return sorted([part.name, (stat := part.stat()).st_size, stat.st_mtime_ns] for part in parts)

    def unpack_one(self, one):
        print(f"  unpacking {one.path.name}", flush=True)
        try:
            self.unpack_into(one.path, one.into)
        except (OSError, CantUnpack) as error:
            self.failed[one.path] = one.state, getattr(error, "strerror", None) or str(error)
            return
        self.note_unpacked({**self.noted(), one.into.relative_to(self.root).as_posix(): one.state[1]})
        print(f"  unpacked {one.path.name}" + ("" if self.clean else ", which can be deleted now"), flush=True)

    def unpack_into(self, archive, into):
        """Whole or not at all, and only if there's a game in it."""
        if into.exists():
            raise CantUnpack(f"{into.relative_to(self.root)} is already there, with no game in it")
        new = self.root / LISTS / "unpacking"
        shutil.rmtree(new, ignore_errors=True)
        new.mkdir(parents=True)
        try:
            unpack(archive, new)
            # A link could point at anything in this computer.
            for where, folders, files in os.walk(new):
                for one in (Path(where, name) for name in folders + files):
                    if one.is_symlink():
                        one.unlink()
            found = look_in(new)
            if not (found.folders or found.images or found.archives or any(map(read_package, found.packages)) or (new / "default.xex").is_file()):
                raise CantUnpack("there's no Xbox 360 game in it")
            inside = list(new.iterdir())
            into.parent.mkdir(exist_ok=True)
            (inside[0] if len(inside) == 1 and inside[0].is_dir() else new).rename(into)
        finally:
            shutil.rmtree(new, ignore_errors=True)

    def noted(self):
        """What was unpacked here, by where to, and what each archive was like."""
        try:
            known = json.loads((self.root / LISTS / "unpacked").read_text("utf-8"))
        except (OSError, ValueError):
            known = None
        return known if isinstance(known, dict) else {}

    def note_unpacked(self, known):
        write(self.root / LISTS / "unpacked", json.dumps(known, ensure_ascii=False))

    def delete_unpacked(self):
        """Each archive whose game is ready. Only one that was unpacked here, and that's still the same."""
        known, kept = self.noted(), {}
        ready = [part.path for address, part in self.shared.items() if not address.startswith(LISTS)]
        for into, parts in known.items():
            folder = self.root / into
            paths = [folder.parent.parent / name for name, _, _ in parts]
            try:
                if not any(folder in path.parents for path in ready) or self.look_of(paths) != parts:
                    kept[into] = parts
                    continue
                for path in paths:
                    path.unlink()
                print(f"  deleted {paths[0].name}" + (f" and {len(paths) - 1} more" if len(paths) > 1 else "") + ", as its game is ready", flush=True)
            except FileNotFoundError:
                pass  # deleted by hand
            except OSError as error:
                kept[into] = parts
                print(f"  {paths[0].name} can't be deleted: {error.strerror}", flush=True)
        if kept != known:
            self.note_unpacked(kept)

    def say_skipped(self, skipped):
        for name, why in skipped.items():
            if self.skipped.get(name) != why:
                print(f"  skipped {name}: {why}", flush=True)
        self.skipped = skipped

    def list_games(self, tidy=False):
        """Finds them all. None is read here, but for its name."""
        lists = self.root / LISTS
        lists.mkdir(exist_ok=True)
        shared = {f"Covers/{f.name}": Part(f) for f in (self.root / "Covers").glob("*") if f.suffix in IMAGES and f.is_file()}
        games, waiting, skipped = [], {}, {}
        for name, system, files in find_games(self.root, skipped.__setitem__):
            try:
                wrong = self.wrong_with(files, len(games))
                if wrong:
                    skipped[name] = wrong
                    continue
                shown, stamp = self.describe(name, system, files, {game["id"] for game in games} if UNPACKED in files[-1][1].path.parts else ())
                if stamp in self.broken:
                    skipped[name] = self.broken[stamp]
                    continue
                listed = shown["files"]
                if self.stamp_of(listed) != stamp:
                    waiting[listed] = Waiting(name, stamp, files)
            except OSError as error:  # taken away, or still being copied
                skipped[name] = error.strerror or str(error)
                continue
            games.append(shown)
            shared[listed] = Part(self.root / listed)
            shared.update(files)
        archives, why = self.find_archives()
        for one in archives:
            shown = {"id": self.id_in(one.into, {game["id"] for game in games}), "name": one.into.name[:60], "system": "Xbox 360", "size": sum(size for _, size, _ in one.state[1])}
            shown["files"] = f"{LISTS}/{shown['id']}.json"
            if len(games) < GAMES_MAX and shown["files"] not in shared:
                games.append(shown)
                waiting[shown["files"]] = one
        if tidy:
            for old in lists.glob("*.json"):
                if f"{LISTS}/{old.name}" not in shared:
                    old.unlink()
        self.games, self.waiting = games, waiting
        self.publish(shared)
        self.say_skipped(skipped | why)
        self.scanned = time.monotonic()
        return len(games) - len(archives)

    def wrong_with(self, files, count):
        for path, part in files:
            if not all(map(is_name, path.split("/"))) or part.length() > FILE_MAX:
                return f"the console can't keep {path}"
            if self.only_whole and part != Part(self.root / path):
                return "another web server can't share it, as it's an image or isn't where the console wants it"
        return "it's too many for the console" if len(files) > FILES_MAX or count == GAMES_MAX else None

    def id_in(self, into, taken):
        """An archive's game has the same one before and after it's unpacked, also if there's another archive in it."""
        outer = [folder for folder in (into, *into.parents) if folder.parent.name == UNPACKED][-1]
        for folder in (outer, into):
            one = hashlib.sha256(folder.relative_to(self.root).as_posix().encode()).hexdigest()[:16]
            if one not in taken:
                break
        return one

    def describe(self, name, system, files, taken):
        """What the console is told of a game, and what tells whether it changed."""
        path, main = files[-1]
        game = hashlib.sha256(path.encode()).hexdigest()[:16]
        into = next((folder for folder in main.path.parents if folder.parent.name == UNPACKED), None)
        # One that was listed by its path goes on that way.
        if into and not (self.root / LISTS / f"{game}.json").is_file() and (one := self.id_in(into, taken)) not in taken:
            game = one
        sizes = [part.length() for _, part in files]
        # As it always was for whole files, so that they aren't read again.
        stamp = hashlib.sha256(json.dumps([[path, size, part.path.stat().st_mtime_ns] + ([part.start] if part.size is not None else [])
                                           for (path, part), size in zip(files, sizes)]).encode()).hexdigest()
        shown = {"id": game, "name": name[:60], "system": system, "size": sum(sizes), "files": f"{LISTS}/{game}.json", "path": path}
        if system == "Xbox 360" and (title := title_id(*files[-1])):
            shown["title"] = title
        if path.startswith("Games/") and any(one.startswith("Content/") for one, _ in files):
            shown["streaming"] = False  # the console looks for those on its hard drive
        return shown, stamp

    def stamp_of(self, listed):
        """What the game was like when its list was written."""
        path = self.root / listed
        try:
            written = path.stat().st_mtime_ns
            if self.stamps.get(listed, (None,))[0] != written:
                self.stamps[listed] = written, json.loads(path.read_text("utf-8")).get("stamp")
            return self.stamps[listed][1]
        except (OSError, ValueError, AttributeError):
            return None

    def read_game(self, address, one):
        """Writes its list, with what the console checks each block by. Whether it could."""
        if self.stamp_of(address) == one.stamp:
            return True  # another program did it meanwhile
        total, done, shown = sum(part.length() for _, part in one.files) or 1, 0, -1
        print(f"  reading {one.name}", flush=True)

        def told(count):
            nonlocal done, shown
            done += count
            if sys.stdout.isatty() and (now := 100 * done // total) != shown:
                shown = now
                print(f"\r  {now}%", end="\r", flush=True)

        try:
            sizes = [part.length() for _, part in one.files]
            with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
                described = [{"path": path, "size": size, "blocks": blocks}
                             for (path, _), size, blocks in zip(one.files, sizes, pool.map(lambda file: blocks_of(file[1], told), one.files))]
            write(self.root / address, json.dumps({"block": BLOCK, "stamp": one.stamp, "files": described}))
        except OSError as error:
            self.broken[one.stamp] = error.strerror or str(error)
            return False
        print(f"  ready: {one.name}", flush=True)
        return True

    def publish(self, shared=None):
        if shared is not None:
            self.shared = shared
        # Another web server has nobody to make them ready.
        games = [game for game in self.games if not self.only_whole or game["files"] not in self.waiting]
        text = json.dumps({"format": FORMAT, "name": self.name, "streaming": self.streaming, "games": games}, ensure_ascii=False, indent="\t")
        write(self.root / "games.json", text)
        self.shared["games.json"] = Part(self.root / "games.json", text=text.encode())

    def refresh(self, at_once=False):
        """Looks for new games. Who asked only waits a little, as a big one that's new takes longer to be ready."""
        if (not at_once and time.monotonic() - self.scanned < RESCAN_SECONDS) or not self.busy.acquire(blocking=False):
            return

        def run():
            try:
                self.scan()
            finally:
                self.busy.release()

        scan = threading.Thread(target=run, daemon=True)
        scan.start()
        scan.join(0 if at_once else WAIT_SECONDS)

    def is_ready(self, address):
        """Whether this list can be sent. If it can't, its game is the next to be made ready."""
        if address not in self.waiting:
            return True
        if address not in self.wanted:
            self.wanted.append(address)
        until = time.monotonic() + WANTED_SECONDS
        while address in self.waiting and time.monotonic() < until:
            self.refresh(at_once=True)
            time.sleep(0.1)
        return address not in self.waiting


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
            elif path.startswith(LISTS) and not shelf.is_ready(path):
                return self.refuse(503, Retry_After="15")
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


def read_config(path, known):
    """The settings in a file with a "name = value" in each line."""
    found = {}
    try:
        lines = Path(path).read_text("utf-8-sig").splitlines()
    except (OSError, ValueError) as error:
        sys.exit(f"{path} can't be read: {error}")
    for number, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, _, value = (part.strip() for part in line.partition("="))
        if name not in known:
            print(f"{path}, line {number}: there's no setting called {name}", file=sys.stderr, flush=True)
            continue
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        found[name] = value
    return found


def configure(options):
    """Takes what the service's file says, for all that wasn't said when it was started."""
    chosen = read_config(options.config, ("folder", "name", "streaming", "clean", "port", "password"))
    for name in ("streaming", "clean"):
        if (chosen.setdefault(name, "off") or "off") not in ("on", "off"):
            sys.exit(f"{options.config}: {name} is on or off")
    options.clean = chosen["clean"] == "on"
    if options.port is None and chosen.get("port"):
        if not re.fullmatch(r"\d{1,5}", chosen["port"]):
            sys.exit(f"{options.config}: the port is a number")
        options.port = int(chosen["port"])
    options.name = options.name or chosen.get("name", "")
    options.password = options.password or chosen.get("password", "")
    root = Path(options.folder or chosen.get("folder", ""))
    # Never made here: its drive may not be there yet.
    if not root.is_absolute() or not root.is_dir():
        sys.exit(f"{options.config}: " + (f"there's no folder {root}" if root.is_absolute() else "say the games' folder, from the / on"))
    return root, (options.streaming or chosen["streaming"]) == "on"


def main():
    parser = argparse.ArgumentParser(description="Shares copies of your own games with your Xbox 360, for Xtreme360 to install or play.")
    parser.add_argument("folder", nargs="?", help="where your games are; made if it isn't there, and remembered for the next time")
    parser.add_argument("--name", default="", help="what Xtreme360 shows (the folder's name)")
    parser.add_argument("--port", type=int, help="8360, if it isn't said")
    parser.add_argument("--password", default=os.environ.get("XTREME360_PASSWORD", ""), help="asked of whoever connects")
    parser.add_argument("--streaming", choices=("on", "off"), help="lets Xbox 360 games be played over the network, without downloading them; off at first, and remembered")
    parser.add_argument("--prepare", action="store_true", help="make every game ready now, delete the archives it unpacked, and end")
    parser.add_argument("--keep", action="store_true", help="with --prepare, delete nothing")
    parser.add_argument("--index-only", action="store_true", help="write the lists for another web server to share")
    parser.add_argument("--config", help="a file with these settings, as the Linux service has; nothing is remembered then")
    options = parser.parse_args()
    options.clean = False
    root, streaming = configure(options) if options.config else (choose_folder(options.folder), choose_streaming(options.streaming))
    options.port = options.port or 8360
    try:
        for name in ("Games", "Content/0000000000000000", "Roms", "Covers"):
            (root / name).mkdir(parents=True, exist_ok=True)
    except OSError as error:
        sys.exit(f"{root} can't be used: {error.strerror}")
    shelf = Shelf(root, options.name or root.name, options.index_only, streaming, not options.keep if options.prepare else options.clean)
    if options.prepare:
        try:
            count = shelf.scan()
        except KeyboardInterrupt:
            sys.exit("\nStopped. What's ready stays, and the rest goes on the next time / O que ficou pronto continua, e o resto segue na próxima vez")
        print(f"{count} games ready / {count} jogos prontos" + (f", {len(shelf.skipped)} skipped / ignorados" if shelf.skipped else ""))
        return
    if options.index_only:
        print(f"{shelf.scan()} games in {root / 'games.json'}")
        return
    try:
        server = http.server.ThreadingHTTPServer(("", options.port), handler(shelf, options.password))
    except OSError as error:
        sys.exit(f"port {options.port} can't be used, perhaps the server is already running: {error.strerror}")
    server.daemon_threads = True
    print("For digital preservation only: copies of media you own / Só para preservação digital: cópias de mídias suas", flush=True)
    print(f"Folder / Pasta: {root}", flush=True)
    print("Streaming: on" if shelf.streaming else f"Streaming: off (to turn it on: {'streaming = on' if options.config else '--streaming on'})", flush=True)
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
