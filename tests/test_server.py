# SPDX-License-Identifier: GPL-3.0-or-later
import base64
import hashlib
import http.client
import http.server
import json
import io
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import xtreme360_server as server


def disc_image(files, start):
    """An Xbox 360 disc's image, with each folder's entries as a tree that leans to the right."""
    sector = 2048
    image = bytearray(40 * sector)

    def add(data):
        at = len(image) // sector
        image.extend(data + bytes(-len(data) % sector))
        return at

    def folder(tree):
        table = bytearray()
        entries = sorted(tree.items())
        for i, (name, data) in enumerate(entries):
            where, size = folder(data) if isinstance(data, dict) else (add(data), len(data))
            entry_bytes = (14 + len(name) + 3) // 4 * 4
            right = (len(table) + entry_bytes) // 4 if i + 1 < len(entries) else 0
            entry = struct.pack("<HHIIBB", 0, right, where, size, 0x10 if isinstance(data, dict) else 0x80, len(name)) + name.encode()
            table.extend(entry.ljust(entry_bytes, b"\xff"))
        return add(bytes(table)), len(table)

    where, size = folder(files)
    image[32 * sector:32 * sector + 28] = server.DISC_MAGIC + struct.pack("<II", where, size)
    return bytes(start) + bytes(image)


def program(title, disc=0, discs=0):
    """A default.xex with nothing but what says which game it is."""
    data = bytearray(0x200)
    data[:4], data[0x14:0x18] = b"XEX2", (1).to_bytes(4, "big")
    data[0x18:0x20] = bytes.fromhex("0004000600000100")
    data[0x10C:0x110] = bytes.fromhex(title)
    data[0x112:0x114] = bytes((disc, discs))
    return bytes(data)


def package(name, kind, title):
    header = bytearray(0x600)
    header[:4], header[0x344:0x348], header[0x360:0x364] = b"LIVE", bytes.fromhex(kind), bytes.fromhex(title)
    header[0x411:0x411 + 2 * len(name)] = name.encode("utf-16-be")
    return bytes(header)


def has_zstd():
    try:
        return bool(server.zstd())
    except OSError:
        return False


def zar(files):
    """Files one after the other, in blocks that are compressed, and a tree of them."""
    data, tree, names = b"", [], bytearray()
    folders = {"": {}}
    for path, inside in files.items():
        folder, _, name = path.rpartition("/")
        folders.setdefault(folder, {})[name] = (len(data), len(inside))
        if folder:
            folders[""][folder] = None
        data += inside

    def named(name):
        at = len(names)
        names.extend(bytes([len(name)]) + name.encode())
        return at

    tree = [[0x7FFFFFFF, 1, len(folders[""]), 0]]
    later = []
    for name, file in folders[""].items():
        if file:
            tree.append([1 << 31 | named(name), file[0], file[1], 0])
        else:
            later.append((len(tree), name))
            tree.append([named(name), 0, 0, 0])
    for at, folder in later:
        tree[at][1:3] = len(tree), len(folders[folder])
        tree += [[1 << 31 | named(name), file[0], file[1], 0] for name, file in folders[folder].items()]
    data += bytes(-len(data) % 65536)
    packed, groups = b"", b""
    blocks = [data[i:i + 65536] for i in range(0, len(data), 65536)]
    for i in range(0, len(blocks), 16):
        start, sizes = len(packed), []
        for number, block in enumerate(blocks[i:i + 16]):
            small = subprocess.run(["zstd", "-c", "-q"], input=block, stdout=subprocess.PIPE, check=True).stdout
            small = block if number == 3 or len(small) >= 65536 else small
            packed += small
            sizes.append(len(small) - 1)
        groups += struct.pack(">Q16H", start, *sizes, *[0] * (16 - len(sizes)))
    sections = [packed, groups, bytes(names), b"".join(struct.pack(">4I", *one) for one in tree), b"", b""]
    foot, at = b"", 0
    for section in sections:
        foot += struct.pack(">QQ", at, len(section))
        at += len(section)
    return b"".join(sections) + foot + bytes(32) + struct.pack(">QII", at + 144, 0x61BF3A01, 0x169F52D6)


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.big = bytes(range(256)) * 20000  # more than a block
        self.put("Games/My Game/default.xex", b"XEX2")
        self.put("Games/My Game/data/level.bin", self.big)
        self.put("Games/Not a game/readme.txt", b"")
        header = bytearray(0x600)
        header[:4] = b"LIVE"
        header[0x411:0x411 + 18] = "Meu Jogo\0".encode("utf-16-be")
        self.put("Content/0000000000000000/584109FF/000D0000/ABCDEF", bytes(header))
        self.put("Content/0000000000000000/584109FF/000D0000/ABCDEF.data/Data0000", b"x")
        self.put("Content/0000000000000000/584109FF/00000001/SAVE", bytes(header))
        self.put("Roms/PS1/Disc/a.cue", b'FILE "a.bin" BINARY\n')
        self.put("Roms/PS1/Disc/a.bin", b"track")
        self.put("Roms/PS1/Disc/all.m3u", b"a.cue\n")
        self.put("Roms/NES/b\u00e9.nes", b"NES")
        self.put("Roms/NES/good.nes", b"NES")
        self.put("Covers/good.png", b"PNG")
        self.put("Covers/notes.txt", b"no")
        self.put("secret.txt", b"no")
        self.shelf = server.Shelf(self.root, "Mine")
        self.assertEqual(self.shelf.scan(), 5)

    def tearDown(self):
        self.folder.cleanup()

    def put(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def games(self):
        index = json.loads((self.root / "games.json").read_text("utf-8"))
        self.assertEqual(index["format"], "xtreme360-games-1")
        return {game["name"]: game for game in index["games"]}

    def files(self, name):
        listed = json.loads((self.root / self.games()[name]["files"]).read_text("utf-8"))
        return [file["path"] for file in listed["files"]], listed

    def test_lists(self):
        self.assertEqual(set(self.games()), {"My Game", "Meu Jogo", "all", "good", "b\u00e9"})
        self.assertEqual(self.games()["b\u00e9"]["path"], "Roms/NES/be.nes")
        self.assertEqual(self.files("all")[0], ["Roms/PS1/Disc/a.bin", "Roms/PS1/Disc/a.cue", "Roms/PS1/Disc/all.m3u"])
        self.assertEqual(self.files("Meu Jogo")[0][-1], "Content/0000000000000000/584109FF/000D0000/ABCDEF")
        paths, listed = self.files("My Game")
        self.assertEqual(paths[-1], "Games/My Game/default.xex")
        level = listed["files"][0]
        self.assertEqual(level["blocks"], [hashlib.sha256(self.big[i:i + server.BLOCK]).hexdigest() for i in (0, server.BLOCK)])

    def test_changes(self):
        before = self.files("good")[1]["files"][0]["blocks"]
        self.put("Roms/NES/good.nes", b"NES 2")
        (self.root / "Games/My Game/default.xex").unlink()
        self.assertEqual(self.shelf.scan(), 4)
        self.assertNotEqual(self.files("good")[1]["files"][0]["blocks"], before)
        self.assertEqual(len(list((self.root / ".xtreme360").glob("*.json"))), 4)

    def test_disc_images(self):
        files = {"default.xex": program("45410830"), "data": {"level.bin": self.big, "more": {"a.txt": b"a"}}, "empty.txt": b"",
                 "$SystemUpdate": {"system.manifest": b"no"}}
        for start in (0, 0x2080000):
            self.put("Games/Um Jôgo; o retorno, edição de colecionador.iso", disc_image(files, start))
            self.shelf.scan()
            name = "Um Jôgo; o retorno, edição de colecionador"
            self.assertEqual(self.games()[name]["title"], "45410830")
            paths, listed = self.files(name)
            folder = "Games/Um Jogo o retorno edicao de colecionador/"
            self.assertEqual({path.removeprefix(folder) for path in paths}, {"data/level.bin", "data/more/a.txt", "empty.txt", "default.xex"})
            self.assertEqual(paths[-1], folder + "default.xex")
            level = next(file for file in listed["files"] if file["path"].endswith("level.bin"))
            self.assertEqual(level["blocks"], [hashlib.sha256(self.big[i:i + server.BLOCK]).hexdigest() for i in (0, server.BLOCK)])
            part = self.shelf.shared[folder + "data/level.bin"]
            self.assertEqual(part.read(len(self.big) * 2), self.big)
        # Cut short, as it is while it's copied; what isn't an image; and one that was extracted.
        self.put("Games/Um Jôgo; o retorno, edição de colecionador.iso", disc_image(files, 0)[:3000000])
        self.put("Games/Other.iso", b"no" * 100000)
        self.put("Games/My Game.iso", disc_image(files, 0))
        before = len(self.games())
        self.shelf.scan()
        self.assertEqual(len(self.games()), before - 1)
        self.assertEqual(set(self.shelf.skipped), {"Um Jôgo; o retorno, edição de colecionador.iso", "Other.iso"})
        self.assertTrue((self.root / "Games/Other.iso").exists())

    def put_zip(self, name, files, age=60):
        made = io.BytesIO()
        with zipfile.ZipFile(made, "w", zipfile.ZIP_DEFLATED) as file:
            for inner, data in files.items():
                file.writestr(inner, data)
        self.put(name, made.getvalue())
        self.age(name, age)

    def age(self, name, seconds=60):
        os.utime(self.root / name, (time.time() - seconds,) * 2)

    def test_archives(self):
        image = disc_image({"default.xex": program("45410001"), "level.bin": self.big}, 0)
        self.put_zip("Games/Zipped.zip", {"game.iso": image, "read me.txt": b""})
        self.put_zip("Games/Folder (USA).zip", {"Inner/default.xex": program("45410002"), "Inner/data.zip": b"its own"})
        self.put_zip("Games/Named by its folder/x-g.zip", {"x-g/x-g.iso": image})
        self.put_zip("Games/Inside another.zip", {"again.zip": (self.root / "Games/Zipped.zip").read_bytes()})
        self.put_zip("Games/Nothing.zip", {"read me.txt": b"no"})
        self.put_zip("Games/Coming.zip", {"game.iso": image}, 0)
        self.put_zip("Games/By hand.zip", {"By hand.iso": image})
        self.put("Games/By hand.iso", image)
        self.put("Games/Cut.zip", (self.root / "Games/Zipped.zip").read_bytes()[:3000])
        self.age("Games/Cut.zip")
        self.put("Games/Second.part2.rar", b"Rar!")
        self.shelf.scan()
        names = {"Zipped", "Folder (USA)", "Named by its folder", "By hand"}
        self.assertLessEqual(names, set(self.games()))
        self.assertEqual(self.games()["Zipped"]["path"], "Games/Zipped/default.xex")
        self.assertEqual(set(self.shelf.skipped), {"Nothing.zip", "Coming.zip", "Cut.zip"})
        self.assertFalse((self.root / "Games/Unpacked/By hand").exists() or (self.root / ".xtreme360/unpacking").exists())
        self.assertFalse((self.root / "Games/Unpacked/Folder (USA)/Unpacked").exists())
        self.assertTrue((self.root / "Games/Unpacked/Inside another/Unpacked/again/game.iso").is_file())
        # The archive can go, and one that's whole by now comes.
        (self.root / "Games/Zipped.zip").unlink()
        self.age("Games/Coming.zip")
        self.shelf.scan()
        self.assertLessEqual(names | {"Coming"}, set(self.games()))
        self.assertEqual(set(self.shelf.skipped), {"Nothing.zip", "Cut.zip"})

    def test_archives_in_parts(self):
        seven = server.seven_zip()
        if not seven:
            self.skipTest("7-Zip isn't here")
        image = disc_image({"default.xex": program("45410001"), "level.bin": os.urandom(300000)}, 0)
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "game.iso").write_bytes(image)
            for name in ("Seven.7z", "Zip.zip"):
                target = self.root / "Games" / name
                subprocess.run([seven, "a", "-v100k", str(target), str(Path(folder) / "game.iso")], check=True, stdout=subprocess.DEVNULL)
            subprocess.run([seven, "a", "-psecret", "-mhe=on", str(self.root / "Games/Locked.7z"), str(Path(folder) / "game.iso")], check=True, stdout=subprocess.DEVNULL)
        for part in (self.root / "Games").glob("*.*"):
            self.age(f"Games/{part.name}")
        last = max((self.root / "Games").glob("Zip.zip.*"))
        last.rename(self.root / "last")
        self.shelf.scan()
        self.assertIn("Seven", self.games())
        self.assertEqual(set(self.shelf.skipped), {"Zip.zip.001", "Locked.7z"})
        (self.root / "last").rename(last)
        self.shelf.scan()
        self.assertEqual(self.files("Zip")[0], ["Games/Zip/level.bin", "Games/Zip/default.xex"])

    def test_discs(self):
        add_on = package("Data", "00000002", "545408A7")
        installs = {"default.xex": program("545408A7", 1, 2), "content": {"0000000000000000": {"545408A7": {"00000002": {"545408A700000000": add_on + self.big}}}}}
        plays = {"default.xex": program("545408A7", 2, 2), "level.bin": b"level"}
        self.put("Games/Two Discs/DVD1/x.disc1.iso", disc_image(installs, 0))
        self.shelf.scan()
        self.assertEqual(self.games()["Two Discs"]["path"], "Games/Two Discs/default.xex")  # all there is so far
        self.put("Games/Two Discs/DVD2/x.disc2.iso", disc_image(plays, 0))
        for number in (1, 2):
            self.put(f"Games/Both Play/Disc {number}/game.iso", disc_image({"default.xex": program("4D530001", number, 2)}, 0))
        self.shelf.scan()
        games = self.games()
        self.assertLessEqual({"Two Discs", "Both Play Disc 1", "Both Play Disc 2"}, set(games))
        self.assertEqual(len(games), 8)
        add_on_path = "Content/0000000000000000/545408A7/00000002/545408A700000000"
        self.assertEqual(self.files("Two Discs")[0], [add_on_path, "Games/Two Discs/level.bin", "Games/Two Discs/default.xex"])
        self.assertEqual(self.shelf.shared[add_on_path].read(1 << 30), add_on + self.big)
        self.assertIs(games["Two Discs"]["streaming"], False)
        self.assertNotIn("streaming", games["Both Play Disc 1"])

    def test_loose_packages(self):
        self.put("Games/ABCD", package("Arcade", "000D0000", "58410001"))
        self.put("Games/On demand/EF01", package("On Demand", "00007000", "58410002"))
        self.put("Games/On demand/EF01.data/Data0000", b"x")
        self.put("Games/UPDATE", package("Patch", "000B0000", "58410002"))
        self.put("Games/LICENSE", b"text")
        self.shelf.scan()
        self.assertEqual(self.games()["Arcade"]["path"], "Content/0000000000000000/58410001/000D0000/ABCD")
        folder = "Content/0000000000000000/58410002/00007000/EF01"
        self.assertEqual(self.files("On Demand")[0], [folder + ".data/Data0000", folder])
        self.assertEqual(set(self.shelf.skipped), {"UPDATE"})

    def test_loose_roms(self):
        self.put("Roms/Loose (USA, Europe).sfc", b"SNES")
        self.put("Roms/loose.gbc", b"GBC")
        self.put("Roms/My Disc/Game, The (Track 1).bin", b"one")
        self.put("Roms/My Disc/Game, The (Track 2).bin", b"two")
        self.put("Roms/My Disc/Game, The.cue", b'FILE "Game, The (Track 1).bin" BINARY\n  TRACK 01\nFILE "Game, The (Track 2).bin" BINARY\n')
        self.shelf.scan()
        games = self.games()
        self.assertEqual(games["Loose (USA, Europe)"]["path"], "Roms/SNES/Loose (USA Europe).sfc")
        self.assertEqual(games["loose"]["path"], "Roms/GBC/loose.gbc")
        paths, _ = self.files("Game, The")
        self.assertEqual(paths, ["Roms/PS1/My Disc/" + name for name in ("Game The (Track 1).bin", "Game The (Track 2).bin", "Game The.cue")])
        cue = self.shelf.shared[paths[-1]].read(1000)
        self.assertEqual(cue, b'FILE "Game The (Track 1).bin" BINARY\n  TRACK 01\nFILE "Game The (Track 2).bin" BINARY\n')
        plain = server.Shelf(self.root, "Mine", only_whole=True)
        plain.scan()
        self.assertEqual(set(self.games()), {"My Game", "Meu Jogo", "all", "good"})

    def test_more_kinds_of_image(self):
        files = {"default.xex": program("12345678"), "data": {"level.bin": self.big}}
        disc = disc_image(files, 0x2080000)
        cso = struct.pack("<4sIQIBBH", b"CISO", 24, len(disc), 2048, 1, 2, 0)
        blocks, index, at = [], [], (24 + 4 * (len(disc) // 2048 + 1) + 3) // 4
        for i in range(0, len(disc), 2048):
            packer = zlib.compressobj(9, zlib.DEFLATED, -15)
            packed = packer.compress(disc[i:i + 2048]) + packer.flush()
            plain = len(packed) >= 2048
            data = (disc[i:i + 2048] if plain else packed)
            blocks.append(data + bytes(-len(data) % 4))
            index.append(at | plain << 31)
            at += len(blocks[-1]) // 4
        self.put("Games/Packed.cso", cso + struct.pack(f"<{len(index) + 1}I", *index, at) + b"".join(blocks))
        half = len(disc) // 2048 // 3 * 2048
        for i, name in enumerate(("Cut.iso.001", "Cut.iso.002", "Cut.iso.003")):
            self.put("Games/" + name, disc[i * half:(i + 1) * half if i < 2 else None])
        self.put("Games/Two.1.iso", disc[:half * 2])
        self.put("Games/Two.2.iso", disc[half * 2:])
        self.put("Games/Other.xiso.iso", disc)
        self.put("Games/picture.img", b"no disc")
        names = ["Packed", "Cut", "Two", "Other"]
        if shutil.which("zstd") and has_zstd():
            self.put("Games/Archive.zar", zar({"default.xex": program("12345678"), "data/level.bin": self.big, "$SystemUpdate/a": b"no"}))
            names.append("Archive")
        self.shelf.scan()
        for name in names:
            self.assertEqual(self.games()[name]["title"], "12345678", name)
            paths, listed = self.files(name)
            level = next(file for file in listed["files"] if file["path"].endswith("data/level.bin"))
            self.assertEqual((len(paths), level["size"]), (2, len(self.big)), name)
            self.assertEqual(level["blocks"], [hashlib.sha256(self.big[i:i + server.BLOCK]).hexdigest() for i in (0, server.BLOCK)], name)
            part = self.shelf.shared[f"Games/{name}/data/level.bin"]
            with part.open() as file:
                file.seek(part.start + 70000)
                self.assertEqual(file.read(300000), self.big[70000:370000], name)
        self.assertEqual(self.shelf.skipped.keys(), {"picture.img"})
        # One that isn't whole is told, and never shared.
        for name in names:
            for path in (self.root / "Games").glob(f"{name}.*"):
                path.write_bytes(path.read_bytes()[:-3000000])
        self.shelf.scan()
        self.assertTrue(set(names).isdisjoint(self.games()))

    def test_ready_when_asked_for(self):
        """Each game shows before it's ready, and the one that's asked for is made ready first."""
        self.put("Games/Loose.iso", disc_image({"default.xex": program("12345678"), "a.bin": self.big}, 0))
        with zipfile.ZipFile(self.root / "Games/Zipped.zip", "w") as file:
            file.writestr("Inside/default.xex", program("12345679"))
        os.utime(self.root / "Games/Zipped.zip", (1, 1))
        self.shelf.list_games()
        before = self.games()
        self.assertEqual(before["Zipped"]["files"], f".xtreme360/{before['Zipped']['id']}.json")
        self.assertEqual({one for one in before if before[one]["files"] in self.shelf.waiting}, {"Loose", "Zipped"})
        order, read, unpack = [], self.shelf.read_game, self.shelf.unpack_one
        self.shelf.read_game = lambda address, one: order.append(one.name) or read(address, one)
        self.shelf.unpack_one = lambda one: order.append(one.path.name) or unpack(one)
        self.assertTrue(self.shelf.is_ready(before["Zipped"]["files"]))
        self.assertEqual(order[:2], ["Zipped.zip", "Zipped"])
        with self.shelf.busy:  # until it has ended
            pass
        self.assertEqual(self.games()["Zipped"]["id"], before["Zipped"]["id"])
        self.assertEqual(self.files("Zipped")[0], ["Games/Zipped/default.xex"])
        self.assertTrue((self.root / "Games/Zipped.zip").exists())
        # What takes longer is told to ask again, and what isn't there isn't there.
        self.put("Games/Loose.iso", disc_image({"default.xex": program("12345678"), "b.bin": self.big}, 0))
        self.shelf.list_games()
        server.WANTED_SECONDS, self.shelf.refresh = 0.2, lambda at_once=False: None
        running = http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.handler(self.shelf, ""))
        threading.Thread(target=running.serve_forever, daemon=True).start()
        connection = http.client.HTTPConnection(*running.server_address)
        for path, status in ((before["Loose"]["files"], 503), (before["Zipped"]["files"], 200), (".xtreme360/0000000000000000.json", 404), (".xtreme360/unpacked", 404)):
            connection.request("GET", "/" + path)
            answer = connection.getresponse()
            answer.read()
            self.assertEqual(answer.status, status, path)
        connection.close()
        running.shutdown()
        running.server_close()

    def test_prepare(self):
        """Makes all ready, and deletes only what it unpacked itself and is still the same."""
        def zipped(name, *inside):
            with zipfile.ZipFile(self.root / "Games" / name, "w") as file:
                for one in inside:
                    file.writestr(one, program("12345678"))
            os.utime(self.root / "Games" / name, (1, 1))

        def prepare(*more):
            return subprocess.run([sys.executable, server.__file__, "--config", str(self.root / "server.conf"), "--prepare", *more],
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", check=True,
                                  env={**os.environ, "PYTHONIOENCODING": "utf-8"}).stdout

        self.put("server.conf", f"# mine\nfolder = {self.root}\nname = \"My shelf\"\n".encode())
        for name in ("One.zip", "Kept.zip"):
            zipped(name, "default.xex")
        zipped("Nothing.zip", "readme.xex")
        self.put("Games/By hand/default.xex", program("12345678"))
        zipped("By hand.zip", "default.xex")
        there = lambda: sorted(path.name for path in (self.root / "Games").glob("*.zip"))
        self.assertIn("8 games ready", prepare("--keep"))
        self.assertEqual(there(), ["By hand.zip", "Kept.zip", "Nothing.zip", "One.zip"])
        zipped("Kept.zip", "default.xex", "another.bin")  # it's a new one now
        self.assertIn("deleted One.zip", prepare())
        self.assertEqual(there(), ["By hand.zip", "Kept.zip", "Nothing.zip"])
        self.assertTrue({"One", "Kept", "By hand"} <= set(self.games()))
        self.assertNotIn("reading", prepare())

    def test_config(self):
        def serve(text, *more):
            self.put("server.conf", text.encode())
            return subprocess.run([sys.executable, server.__file__, "--config", str(self.root / "server.conf"), "--index-only", *more],
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                                  env={**os.environ, "PYTHONIOENCODING": "utf-8"})

        good = f"folder = {self.root}\n"
        for text, more, on in ((good, (), False), (good + "streaming = on\n", (), True), (good + "streaming = on\n", ("--streaming", "off"), False), (good + "streaming =\n", (), False)):
            self.assertEqual(serve(text, *more).returncode, 0, text)
            self.assertIs(json.loads((self.root / "games.json").read_text("utf-8"))["streaming"], on, text)
        for text, why in (("", "say the games' folder"), ("folder = here", "from the / on"), (f"folder = {self.root / 'gone'}", "no folder"),
                          (good + "streaming = yes", "on or off"), (good + "port = many", "a number")):
            done = serve(text)
            self.assertNotEqual(done.returncode, 0, text)
            self.assertIn(why, done.stderr)
        self.assertFalse((self.root / "gone").exists())
        self.assertIn("line 2: there's no setting called colour", serve(good + "colour = red").stderr)

    def test_names(self):
        self.assertEqual(server.name_for_console("a" * 60 + ".nes"), "a" * 38 + ".nes")
        self.assertEqual(server.name_for_console("a" * 60 + ".nes", {"a" * 38 + ".nes"}), "a" * 36 + " 2.nes")
        self.assertEqual(server.name_for_console("日本.gba"), "Game.gba")

    def test_remembers_its_folder(self):
        wanted = self.root / "new one"
        place = {**os.environ, "XDG_CONFIG_HOME": str(self.root / "config"), "APPDATA": str(self.root / "config")}
        program = [sys.executable, str(Path(server.__file__)), "--index-only"]
        for arguments in ([str(wanted)], []):
            done = subprocess.run(program + arguments, env=place, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True)
            self.assertIn("0 games", done.stdout)
        self.assertTrue((wanted / "Content" / "0000000000000000").is_dir() and (wanted / "Roms").is_dir())

    def test_streaming_is_off_until_turned_on(self):
        place = {**os.environ, "XDG_CONFIG_HOME": str(self.root / "config"), "APPDATA": str(self.root / "config")}
        wanted = self.root / "another"
        for arguments, on in (([str(wanted)], False), (["--streaming", "on"], True), ([], True), ([str(wanted)], True), (["--streaming", "off"], False), ([], False)):
            subprocess.run([sys.executable, str(Path(server.__file__)), "--index-only", *arguments], env=place, stdin=subprocess.DEVNULL, capture_output=True, check=True)
            self.assertIs(json.loads((wanted / "games.json").read_text("utf-8"))["streaming"], on, arguments)

    def test_serves(self):
        running = http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.handler(self.shelf, "1234"))
        threading.Thread(target=running.serve_forever, daemon=True).start()
        connection = http.client.HTTPConnection(*running.server_address)

        def get(path, password="1234", **headers):
            headers["Authorization"] = "Basic " + base64.b64encode(f"me:{password}".encode()).decode()
            connection.request("GET", path, headers=headers)
            answer = connection.getresponse()
            return answer.status, answer.read()

        self.assertEqual(get("/games.json")[0], 200)
        self.assertEqual(get("/games.json", "wrong")[0], 401)
        level = "/Games/My%20Game/data/level.bin"
        self.assertEqual(get(level), (200, self.big))
        self.assertEqual(get(level, Range="bytes=4194304-"), (206, self.big[4194304:]))
        self.assertEqual(get(level, Range="bytes=5-9"), (206, self.big[5:10]))
        self.assertEqual(get(level, Range="bytes=99999999-")[0], 416)
        self.assertEqual(get("/Covers/good.png"), (200, b"PNG"))
        for path in ("/secret.txt", "/Covers/notes.txt", "/../secret.txt", "/Games/%2e%2e/secret.txt", "/etc/passwd", "/", "/Games/Not%20a%20game/readme.txt"):
            self.assertEqual(get(path)[0], 404, path)
        # From inside an image, each piece where it is.
        self.put("Games/Disc.iso", disc_image({"default.xex": b"XEX2" + bytes(60), "level.bin": self.big}, 0x2080000))
        self.shelf.scan()
        self.assertEqual(get("/Games/Disc/level.bin", Range="bytes=4194000-4195000"), (206, self.big[4194000:4195001]))
        self.assertEqual(get("/Games/Disc/level.bin"), (200, self.big))
        self.assertEqual(get("/Games/Disc.iso")[0], 404)
        connection.close()
        running.shutdown()
        running.server_close()


if __name__ == "__main__":
    unittest.main()
