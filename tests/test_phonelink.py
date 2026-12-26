import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

from app.core.phonelink import PhoneLink


def fake_reader(path):
    return SimpleNamespace(title=Path(path).stem, artist="a", lyrics=None, synced=[("歌", 1500)])


class PhoneLinkTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name in ("one/song.mp3", "two/song.mp3", "skip.flac"):
            (root / name).parent.mkdir(exist_ok=True)
            (root / name).write_bytes(name.encode())
        self.link = PhoneLink(lambda: root, root / "data" / "phonelink.json", fake_reader)
        self.link.start("127.0.0.1", 0)
        self.addCleanup(self.link.stop)

    def call(self, path, token="", body=None):
        request = urllib.request.Request(f"http://127.0.0.1:{self.link.port}{path}",
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def pair(self):
        return json.loads(self.call("/pair", body={"code": self.link.new_code()})[1])["token"]

    def test_needs_pairing(self):
        self.assertEqual(self.call("/songs")[0], 401)
        self.assertEqual(self.call("/songs", "wrong")[0], 401)

    def test_code_works_once(self):
        code = self.link.new_code()
        self.assertEqual(self.call("/pair", body={"code": code})[0], 200)
        self.assertEqual(self.call("/pair", body={"code": code})[0], 403)

    def test_five_wrong_tries_end_the_code(self):
        code = self.link.new_code()
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(5):
            self.assertEqual(self.call("/pair", body={"code": wrong})[0], 403)
        self.assertEqual(self.call("/pair", body={"code": code})[0], 403)

    def test_songs_file_and_lyrics(self):
        token = self.pair()
        songs = json.loads(self.call("/songs", token)[1])["songs"]
        self.assertEqual([s["name"] for s in songs], ["song.mp3", "song (2).mp3"])
        key = songs[1]["id"]
        self.assertEqual(self.call(f"/song/{key}/file", token)[1], b"two/song.mp3")
        self.assertEqual(self.call(f"/song/{key}/lyrics", token)[1].decode(), "[00:01.50]歌")
        self.assertEqual(self.call("/song/../file", token)[0], 404)

    def test_search_queue_and_job(self):
        token = self.pair()
        done = Path(self.link._folder()) / "one" / "song.mp3"
        row = SimpleNamespace(id=7, title="t", artist="a", state="done", percent=None, error="", path=str(done))
        self.link.desk = SimpleNamespace(search=lambda q: [{"id": q}], add=lambda v: 7,
                                         job=lambda i: row if i == 7 else None)
        found = json.loads(self.call("/search?q=%E6%AD%8C", token)[1])["songs"]
        self.assertEqual(found, [{"id": "歌"}])
        self.assertEqual(json.loads(self.call("/jobs", token, {"id": "abcdefghijk"})[1]), {"id": 7})
        self.assertEqual(self.call("/jobs", token, {"id": "../etc"})[0], 400)
        self.assertEqual(self.call("/jobs", "wrong", {"id": "abcdefghijk"})[0], 401)
        songs = json.loads(self.call("/songs", token)[1])["songs"]
        self.assertEqual(json.loads(self.call("/jobs/7", token)[1])["song"], songs[0]["id"])
        self.assertEqual(self.call("/jobs/8", token)[0], 404)

    def test_forget(self):
        token = self.pair()
        self.link.forget()
        self.assertEqual(self.call("/songs", token)[0], 401)


if __name__ == "__main__":
    unittest.main()
