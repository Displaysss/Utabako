import unittest

from app.core.meta import playlist


class Fake:
    def get_playlist(self, playlist_id, limit=None):
        return {"title": "Mine", "tracks": [{"videoId": "a"}, {"videoId": None}, {"videoId": "a"}, {"videoId": "b"}]}


class PlaylistTest(unittest.TestCase):
    def test_unplayable_and_repeats_are_dropped(self):
        name, songs = playlist.expand("https://www.youtube.com/playlist?list=PLabcdefghijk123456", Fake())
        self.assertEqual((name, [s[-1] for s in songs]), ("Mine", ["a", "b"]))

    def test_mixes_are_refused(self):
        with self.assertRaises(ValueError):
            playlist.expand("https://www.youtube.com/playlist?list=RDabcdefghijk", Fake())
