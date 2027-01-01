# SPDX-License-Identifier: GPL-3.0-or-later
import base64
import hashlib
import http.client
import http.server
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import xtreme360_server as server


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
        self.put("Roms/NES/b\xc3\xa9.nes".encode().decode("latin-1").encode("latin-1").decode(), b"NES")
        self.put("Roms/NES/good.nes", b"NES")
        self.put("Covers/good.png", b"PNG")
        self.put("Covers/notes.txt", b"no")
        self.put("secret.txt", b"no")
        self.shelf = server.Shelf(self.root, "Mine")
        self.assertEqual(self.shelf.scan(), 4)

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
        self.assertEqual(set(self.games()), {"My Game", "Meu Jogo", "all", "good"})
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
        self.assertEqual(self.shelf.scan(), 3)
        self.assertNotEqual(self.files("good")[1]["files"][0]["blocks"], before)
        self.assertEqual(len(list((self.root / ".xtreme360").glob("*.json"))), 3)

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
        connection.close()
        running.shutdown()
        running.server_close()


if __name__ == "__main__":
    unittest.main()
