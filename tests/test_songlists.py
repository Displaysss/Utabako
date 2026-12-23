import os
import random
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.gui import discoverlogic
from app.gui.owned import Owned

try:
    from PySide6.QtWidgets import QApplication
    HAVE_QT = True
except ImportError:
    HAVE_QT = False


class OwnedTest(unittest.TestCase):
    def test_matches_by_id_or_by_title_and_artist(self):
        have = Owned()
        have.add("abc", "Song", "Producer feat. Miku", "a.mp3")
        self.assertEqual(have.find("abc", "x", "y"), "a.mp3")
        self.assertEqual(have.find("zzz", "SONG", "Producer, Someone"), "a.mp3")
        self.assertIsNone(have.find("zzz", "Song", "Somebody else"))


class ShelvesTest(unittest.TestCase):
    def test_no_song_appears_twice_and_seeds_are_left_out(self):
        class Fake:
            def get_watch_playlist(self, videoId, radio, limit):
                return {"tracks": [{"videoId": v, "title": v, "artists": []} for v in ("s0", "a", "b")]}

            def search(self, query, filter=None, limit=10):
                return [{"videoId": "b", "title": "b"}, {"videoId": "c", "title": "c"}]

        history = [{"video_id": f"s{i}", "title": "T", "artist": "P"} for i in range(3)]
        shelves = discoverlogic.shelves(history, Fake(), random.Random(1))
        ids = [r["value"] for _title, rows in shelves for r in rows]
        self.assertEqual(sorted(ids), ["a", "b", "c"])


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class SongGridTest(unittest.TestCase):
    def test_shows_eighty_then_more_and_hides_owned(self):
        from app.gui.songgrid import SongGrid
        from app.gui.widgets import MediaCard

        self.app = QApplication.instance() or QApplication([])
        grid = SongGrid(lambda row, _runner: MediaCard(str(row)), None, is_owned=lambda row: row < 5)
        grid.set_rows(list(range(200)))
        self.assertEqual(len(grid.cards), 80)
        self.assertEqual(grid.cards[0].title_label.text(), "5")
        grid.show_more()
        self.assertEqual(len(grid.cards), 160)
        grid.set_hide_owned(False)
        self.assertEqual(grid.cards[0].title_label.text(), "0")


if __name__ == "__main__":
    unittest.main()
